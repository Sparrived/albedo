"""Offline unit tests for albedo-gacha MCP sidecar (no network / AMKR required)."""

from __future__ import annotations

import asyncio
import json
import random
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

from PIL import Image

from mcp.gacha import amkr, charges, curator, members, renderer, rules, server
from mcp.gacha.renderer import themes as renderer_themes
from mcp.gacha.store import (
    DECK_STATUS_ARCHIVED,
    DECK_STATUS_OPEN,
    DECK_STATUS_SEALED,
    DECK_STATUS_WARMING,
    KIND_AWAKENED,
    KIND_DUO,
    KIND_MEMBER,
    KIND_MOMENT,
    KIND_MOOD,
    KIND_RELIC,
    KIND_SPECIAL,
)


class _FakeRequest:
    def __init__(self, payload: dict, headers: dict[str, str] | None = None):
        self._payload = payload
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}

    async def json(self):
        return self._payload


def _seed_state_db(path: Path, group_id: str) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            id TEXT UNIQUE,
            source TEXT,
            channel TEXT,
            role TEXT,
            actor_id TEXT,
            actor_name TEXT,
            kind TEXT,
            content TEXT,
            media_json TEXT,
            ts TEXT
        )
        """
    )
    now = datetime.now(timezone.utc)
    ch = f"qq:group:{group_id}"
    # Insert 25 messages across 3 speakers in last 5 minutes (also qualifies as a moment)
    speakers = [("2388389247", "临雀"), ("737337230", "池宇健"), ("2269039486", "suakitsu")]
    for i in range(25):
        uid, name = speakers[i % 3]
        ts = (now - timedelta(seconds=240 - i * 5)).isoformat().replace("+00:00", "Z")
        conn.execute(
            "INSERT INTO events (id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (f"e-{i}", "qq", ch, "user", uid, name, "message", f"群里正在热烈讨论第 {i} 个梗！", "[]", ts),
        )
    conn.commit()
    conn.close()


class TestGachaMCP(unittest.TestCase):
    def test_members_gather_and_moment_from_albedo_state_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_db = Path(tmp) / "state.db"
            _seed_state_db(state_db, "1057020972")
            found = members.gather_members(state_db, "1057020972", min_messages=8)
            self.assertEqual(len(found), 3)
            ids = {m.user_id for m in found}
            self.assertIn("qq_2388389247", ids)
            m = next(x for x in found if x.user_id == "qq_2388389247")
            members.recent_lines(state_db, "1057020972", m)
            self.assertGreaterEqual(len(m.lines), 8)
            self.assertEqual(m.uid, "2388389247")

            mom = members.find_moment(state_db, "1057020972", datetime.now(timezone.utc))
            self.assertIsNotNone(mom)
            self.assertGreaterEqual(len(mom.lines), 12)
            self.assertEqual(len(mom.cast()), 3)

    def test_end_to_end_mcp_draw_collection_star_gift_trade_and_privacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "gacha"
            home_dir = root / "home"
            state_db = root / "state.db"
            portraits = root / "portraits"
            (portraits / "临雀").mkdir(parents=True)
            (portraits / "临雀" / "ref.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            _seed_state_db(state_db, "1057020972")

            svc = server.GachaService(
                data_dir=data_dir,
                home_dir=home_dir,
                state_db=state_db,
                portraits_dir=portraits,
                rng=random.Random(42),
                webhook_url="",
            )
            # Seed 2 cards using legacy qq_<uid> format
            now_iso = datetime.now(timezone.utc).isoformat()
            c1 = svc.store.add_card(
                group_id="1057020972",
                subject_id="qq_2388389247",
                subject_name="临雀",
                subject_uid="2388389247",
                rarity="R",
                title="凌晨改配置大师",
                skill_name="容器重启术",
                skill_text="一言不合把服务全重建一遍，顺便修好三个暗坑。",
                note="别熬太晚啦喵！",
                stats={"话痨": 82, "夜行": 75, "情绪": 50, "默契": 99, "资历": 95},
                now=now_iso,
                kind=KIND_MEMBER,
            )
            c2 = svc.store.add_card(
                group_id="1057020972",
                subject_id="qq_737337230",
                subject_name="池宇健",
                subject_uid="737337230",
                rarity="R",
                title="句尾自带なのだ",
                skill_name="なのだ无限连",
                skill_text="每句话自动接上なのだ。",
                note="写代码超厉害！",
                stats={"话痨": 95, "夜行": 60, "情绪": 60, "默契": 80, "资历": 90},
                now=now_iso,
                kind=KIND_MEMBER,
            )

            orig_svc, orig_tok = server.service, server.TOKEN
            server.service = svc
            server.TOKEN = "tok-123"
            try:
                def call(payload: dict, headers: dict[str, str]):
                    resp = asyncio.run(server.handle_mcp(_FakeRequest(payload, headers)))
                    return resp.status_code, json.loads(resp.body.decode("utf-8"))

                # Auth check
                code, _ = call({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, {})
                self.assertEqual(code, 401)

                base_h = {"Authorization": "Bearer tok-123"}
                code, body = call({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, base_h)
                self.assertEqual(code, 200)
                self.assertEqual([t["name"] for t in body["result"]["tools"]], ["gacha"])

                alice_h = {
                    **base_h,
                    "X-Albedo-Channel": "qq:group:1057020972",
                    "X-Albedo-Actor-Id": "2269039486",
                    "X-Albedo-Actor": "suakitsu",
                    "X-Albedo-Master": "false",
                }
                master_h = {
                    **base_h,
                    "X-Albedo-Channel": "qq:group:1057020972",
                    "X-Albedo-Actor-Id": "2388389247",
                    "X-Albedo-Actor": "%E4%B8%B4%E9%9B%80",
                    "X-Albedo-Master": "true",
                }

                # Private chat rejected
                _, res = call(
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "draw"}}},
                    {**master_h, "X-Albedo-Channel": "qq:private:2388389247"},
                )
                self.assertTrue(res["result"].get("isError"))

                # Help renders PNG cleanly
                _, res = call(
                    {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "help"}}},
                    alice_h,
                )
                txt = res["result"]["content"][0]["text"]
                self.assertIn("~/gacha_renders/help_", txt)

                # Draw renders PNG cleanly and consumes regen charges (starts full at 3)
                _, res = call(
                    {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "draw"}}},
                    alice_h,
                )
                txt = res["result"]["content"][0]["text"]
                self.assertIn("抽卡成功", txt)
                self.assertIn("剩 2 抽", txt)
                self.assertIn("~/gacha_renders/draw_", txt)
                rendered_files = list((home_dir / "gacha_renders").glob("draw_*.png"))
                self.assertEqual(len(rendered_files), 1)
                self.assertGreater(rendered_files[0].stat().st_size, 5000)

                # Consume remaining 2 initial regen draws -> 4th draw blocked with countdown
                for rid in (60, 61):
                    _, res_n = call(
                        {"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "draw"}}},
                        alice_h,
                    )
                    self.assertIn("抽卡成功", res_n["result"]["content"][0]["text"])
                _, res = call(
                    {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "draw"}}},
                    alice_h,
                )
                self.assertIn("没有可用的抽卡次数", res["result"]["content"][0]["text"])

                # Query charges via MCP works; legacy refresh_now/refresh_times removed
                _, res = call(
                    {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "charges"}}},
                    alice_h,
                )
                ch_txt = res["result"]["content"][0]["text"]
                self.assertIn("自然恢复 0/3", ch_txt)
                self.assertIn("每日首言 0/5", ch_txt)
                _, res = call(
                    {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "refresh_now"}}},
                    master_h,
                )
                self.assertTrue(res["result"].get("isError"))

                # Collection & mine & likeness_on
                _, res = call(
                    {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "collection"}}},
                    alice_h,
                )
                self.assertTrue(
                    "1/2" in res["result"]["content"][0]["text"] or "2/2" in res["result"]["content"][0]["text"]
                )

                _, res = call(
                    {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "mine"}}},
                    master_h,
                )
                self.assertIn("凌晨改配置大师", res["result"]["content"][0]["text"])

                _, res = call(
                    {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "likeness_on"}}},
                    master_h,
                )
                self.assertIn("临雀/ref.png", res["result"]["content"][0]["text"])

                # Star-up with duplicate copies and custom whisper -> legacy awaken action explains removal
                svc.store.grant(group_id="1057020972", owner_id="qq_2388389247", card_id=c2.card_id, now=now_iso)
                svc.store.grant(group_id="1057020972", owner_id="qq_2388389247", card_id=c2.card_id, now=now_iso)
                svc.store.grant(group_id="1057020972", owner_id="qq_2388389247", card_id=c2.card_id, now=now_iso)
                _, res = call(
                    {"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "star", "card": str(c2.no), "note": "二星专属悄悄话！"}}},
                    master_h,
                )
                self.assertIn("2★", res["result"]["content"][0]["text"])
                _, res = call(
                    {"jsonrpc": "2.0", "id": 13, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "star", "card": str(c2.no), "note": "三星满星悄悄话！"}}},
                    master_h,
                )
                self.assertIn("3★", res["result"]["content"][0]["text"])
                _, res = call(
                    {"jsonrpc": "2.0", "id": 14, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "awaken", "card": str(c2.no)}}},
                    master_h,
                )
                self.assertIn("觉醒指令已移除", res["result"]["content"][0]["text"])

                # Default portrait likeness is allowed unless likeness_off is called
                self.assertFalse(svc.store.likeness_denied("1057020972", "qq_2388389247"))
                _, res = call(
                    {"jsonrpc": "2.0", "id": 15, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "likeness_off"}}},
                    master_h,
                )
                self.assertTrue(svc.store.likeness_denied("1057020972", "qq_2388389247"))
                _, res = call(
                    {"jsonrpc": "2.0", "id": 16, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "likeness_on"}}},
                    master_h,
                )
                self.assertFalse(svc.store.likeness_denied("1057020972", "qq_2388389247"))

                # Collection badges still render cleanly without removed bond system
                svc.store.grant(group_id="1057020972", owner_id="qq_2388389247", card_id=c1.card_id, now=now_iso)
                _, res = call(
                    {"jsonrpc": "2.0", "id": 18, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "collection"}}},
                    master_h,
                )
                ctxt = res["result"]["content"][0]["text"]
                self.assertIn("满星大师", ctxt)
                self.assertNotIn("羁绊", ctxt)

                # Direct /slash fast-path returns pure image for image commands and ignores removed /羁绊
                def call_slash(cmd: str, hdrs: dict[str, str]):
                    resp = asyncio.run(server.handle_slash(_FakeRequest({"text": cmd}, hdrs)))
                    return resp.status_code, json.loads(resp.body.decode("utf-8"))

                code, sres = call_slash("/图鉴", master_h)
                self.assertEqual(code, 200)
                self.assertTrue(sres["handled"])
                self.assertEqual(sres["text"], "")
                self.assertEqual(len(sres["images"]), 1)
                self.assertTrue(sres["images"][0].startswith("~/gacha_renders/collection_"))

                code, sres = call_slash("/羁绊", master_h)
                self.assertEqual(code, 200)
                self.assertFalse(sres["handled"])

                code, sres = call_slash("/抽卡 帮助", master_h)
                self.assertEqual(code, 200)
                self.assertEqual(sres["text"], "")
                self.assertTrue(sres["images"][0].startswith("~/gacha_renders/help_"))

                code, sres = call_slash("/不是图鉴命令", master_h)
                self.assertEqual(code, 200)
                self.assertFalse(sres["handled"])
            finally:
                server.service = orig_svc
                server.TOKEN = orig_tok

    def test_art_beat_marks_done_is_idempotent_caps_retries_and_decodes_plus(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "gacha"
            home_dir = root / "home"
            state_db = root / "state.db"
            portraits = root / "portraits"
            portraits.mkdir(parents=True)
            _seed_state_db(state_db, "1057020972")

            buf = BytesIO()
            Image.new("RGB", (64, 64), (120, 180, 240)).save(buf, format="PNG")
            fake_png = buf.getvalue()

            class _StubAMKR:
                def __init__(self, png: bytes):
                    self.configured = True
                    self.png = png
                    self.chat_calls = 0
                    self.image_calls = 0

                def find_portrait(self, name: str):
                    return None

                async def chat(self, system_prompt: str, user_prompt: str) -> str:
                    self.chat_calls += 1
                    return json.dumps(
                        {
                            "title": "星穹觉醒者",
                            "skill_name": "破晓星辉",
                            "skill_text": "群聊高光时刻触发星辉共鸣。",
                            "note": "满星觉醒成功啦！",
                            "scene": "星夜天台上的闪耀剪影",
                        },
                        ensure_ascii=False,
                    )

                async def generate_image(self, prompt: str, reference_paths=None) -> bytes:
                    self.image_calls += 1
                    return self.png

            svc = server.GachaService(
                data_dir=data_dir,
                home_dir=home_dir,
                state_db=state_db,
                portraits_dir=portraits,
                rng=random.Random(7),
                webhook_url="",
            )
            stub = _StubAMKR(fake_png)
            svc.amkr = stub

            now_iso = datetime.now(timezone.utc).isoformat()
            base = svc.store.add_card(
                group_id="1057020972",
                subject_id="qq_737337230",
                subject_name="池宇健",
                subject_uid="737337230",
                rarity="R",
                title="句尾自带なのだ",
                skill_name="なのだ无限连",
                skill_text="每句话自动接上なのだ。",
                note="写代码超厉害！",
                stats={"话痨": 95, "夜行": 60, "情绪": 60, "默契": 80, "资历": 90},
                now=now_iso,
                kind=KIND_MEMBER,
            )
            svc.store.grant(group_id="1057020972", owner_id="qq_1703967297", card_id=base.card_id, now=now_iso)
            job_id = svc.store.add_art_job(
                group_id="1057020972",
                kind=KIND_AWAKENED,
                card_id=base.card_id,
                owner_id="qq_1703967297",
                owner_name="BOT xxdebb1",
                now=now_iso,
            )

            # 1) First art_beat paints the SSR card and marks job done
            asyncio.run(svc.art_beat())
            self.assertEqual(stub.chat_calls, 1)
            self.assertEqual(stub.image_calls, 1)
            self.assertIsNone(svc.store.next_art_job())
            ssr_cards = [c for c in svc.store.cards("1057020972") if c.kind == KIND_AWAKENED]
            self.assertEqual(len(ssr_cards), 1)
            self.assertIsNotNone(svc.store.awakened_from("1057020972", "qq_1703967297", base.card_id))

            # 2) Even if a duplicate job is enqueued for the same owner+base_card, art_beat skips repainting
            dup_job_id = svc.store.add_art_job(
                group_id="1057020972",
                kind=KIND_AWAKENED,
                card_id=base.card_id,
                owner_id="qq_1703967297",
                owner_name="BOT xxdebb1",
                now=now_iso,
            )
            self.assertNotEqual(job_id, dup_job_id)
            asyncio.run(svc.art_beat())
            self.assertEqual(stub.chat_calls, 1)
            self.assertEqual(stub.image_calls, 1)
            self.assertIsNone(svc.store.next_art_job())
            ssr_cards = [c for c in svc.store.cards("1057020972") if c.kind == KIND_AWAKENED]
            self.assertEqual(len(ssr_cards), 1)

            # 3) Repeatedly failing art job on a fresh card stops at ART_MAX_ATTEMPTS instead of looping forever
            failing_stub = _StubAMKR(b"")
            svc.amkr = failing_stub
            base2 = svc.store.add_card(
                group_id="1057020972",
                subject_id="qq_999",
                subject_name="tester",
                subject_uid="999",
                rarity="R",
                title="失败重试卡",
                skill_name="重绘测试",
                skill_text="测试失败次数上限。",
                note="测试",
                stats={},
                now=now_iso,
                kind=KIND_MEMBER,
            )
            svc.store.grant(group_id="1057020972", owner_id="qq_999", card_id=base2.card_id, now=now_iso)
            svc.store.add_art_job(
                group_id="1057020972",
                kind=KIND_AWAKENED,
                card_id=base2.card_id,
                owner_id="qq_999",
                owner_name="tester",
                now=now_iso,
            )
            orig_limit = server.ART_PER_DAY
            orig_max = server.ART_MAX_ATTEMPTS
            server.ART_PER_DAY = 10
            server.ART_MAX_ATTEMPTS = 2
            try:
                asyncio.run(svc.art_beat())
                self.assertIsNotNone(svc.store.next_art_job())
                asyncio.run(svc.art_beat())
                self.assertIsNone(svc.store.next_art_job())
            finally:
                server.ART_PER_DAY = orig_limit
                server.ART_MAX_ATTEMPTS = orig_max

            # 4) X-Albedo-Actor encoded by Go url.QueryEscape ('+' for space) decodes cleanly
            orig_svc, orig_tok = server.service, server.TOKEN
            server.service = svc
            server.TOKEN = "tok-plus"
            try:
                hdrs = {
                    "Authorization": "Bearer tok-plus",
                    "X-Albedo-Channel": "qq:group:1057020972",
                    "X-Albedo-Actor-Id": "1703967297",
                    "X-Albedo-Actor": "BOT+xxdebb1%EF%BC%88test%EF%BC%89",
                    "X-Albedo-Master": "false",
                }
                resp = asyncio.run(
                    server.handle_mcp(
                        _FakeRequest(
                            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "collection"}}},
                            hdrs,
                        )
                    )
                )
                body = json.loads(resp.body.decode("utf-8"))
                self.assertIn("BOT xxdebb1（test）", body["result"]["content"][0]["text"])
            finally:
                server.service = orig_svc
                server.TOKEN = orig_tok

    def test_awakened_ssr_never_drawn_pity_guarantees_ur_and_ur_single_owner_dedupe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=root / "home",
                state_db=root / "state.db",
                portraits_dir=root / "portraits",
                rng=random.Random(123),
                webhook_url="",
            )
            now_iso = datetime.now(timezone.utc).isoformat()
            r_card = svc.store.add_card(
                group_id="1057020972",
                subject_id="qq_1001",
                subject_name="群友A",
                subject_uid="1001",
                rarity="R",
                title="常驻卡",
                skill_name="普通发言",
                skill_text="日常冒泡。",
                note="常驻批注",
                stats={"话痨": 50, "夜行": 50, "情绪": 50, "默契": 50, "资历": 50},
                now=now_iso,
                kind=KIND_MEMBER,
            )
            svc.store.add_card(
                group_id="1057020972",
                subject_id="qq_1001",
                subject_name="群友A",
                subject_uid="1001",
                rarity="SR",
                title="心情卡",
                skill_name="开心发言",
                skill_text="开心冒泡。",
                note="心情批注",
                stats={"话痨": 50, "夜行": 50, "情绪": 50, "默契": 50, "资历": 50},
                now=now_iso,
                kind=KIND_MOOD,
            )
            awakened = svc.store.add_card(
                group_id="1057020972",
                subject_id="qq_1001",
                subject_name="群友A",
                subject_uid="1001",
                rarity="SSR",
                title="专属觉醒卡",
                skill_name="觉醒技能",
                skill_text="只属于觉醒者。",
                note="专属写给觉醒者",
                stats={"话痨": 50, "夜行": 50, "情绪": 50, "默契": 50, "资历": 50},
                now=now_iso,
                kind=KIND_AWAKENED,
                base_card=r_card.card_id,
            )
            svc.store.grant(group_id="1057020972", owner_id="qq_9001", card_id=awakened.card_id, now=now_iso)
            ur_card = svc.store.add_card(
                group_id="1057020972",
                subject_id="",
                subject_name="名场面",
                subject_uid="",
                rarity="UR",
                title="神级名场面",
                skill_name="名场面技能",
                skill_text="全场爆笑。",
                note="哈哈哈哈",
                stats={},
                now=now_iso,
                kind=KIND_MOMENT,
                quote="经典原话",
                cast_ids=["qq_1001", "qq_1002", "qq_1003"],
                cast_names=["群友A", "群友B", "群友C"],
                supply=3,
            )

            # 1) Awakened SSR must never appear in drawable_cards or be drawn even at pity=39
            drawable = svc.store.drawable_cards("1057020972")
            self.assertNotIn(awakened.card_id, {c.card_id for c in drawable})
            for seed in range(25):
                res = rules.draw(drawable, random.Random(seed), pity=rules.PITY_AT - 1)
                self.assertIsNotNone(res)
                self.assertEqual(res.card.card_id, ur_card.card_id)
                self.assertEqual(res.pity_after, 0)

            # 2) Player A at pity=39 draws the UR (issued=1/3), pity resets to 0
            with svc.store._connect() as conn:
                conn.execute(
                    "INSERT INTO players (group_id, owner_id, draw_date, draws_today, total, pity, name) VALUES (?, ?, '', 0, 39, 39, '玩家A')",
                    ("1057020972", "qq_2001"),
                )
            res_a1 = asyncio.run(
                svc.handle_action(
                    {"action": "draw"},
                    channel="qq:group:1057020972",
                    actor_id="2001",
                    actor_name="玩家A",
                    is_master=False,
                )
            )
            self.assertIn("神级名场面", res_a1["content"][0]["text"])
            self.assertIn("保底已重置", res_a1["content"][0]["text"])
            self.assertEqual(svc.store.card("1057020972", ur_card.card_id).issued, 1)
            self.assertEqual(svc.store.player("1057020972", "qq_2001").pity, 0)

            # 3) Even if Player A hits pity=39 again on their next draw, they cannot drain a 2nd copy of the same limited UR
            with svc.store._connect() as conn:
                conn.execute(
                    "UPDATE players SET pity = 39 WHERE group_id = ? AND owner_id = ?",
                    ("1057020972", "qq_2001"),
                )
            res_a2 = asyncio.run(
                svc.handle_action(
                    {"action": "draw"},
                    channel="qq:group:1057020972",
                    actor_id="2001",
                    actor_name="玩家A",
                    is_master=False,
                )
            )
            self.assertNotIn("神级名场面", res_a2["content"][0]["text"])
            self.assertNotIn("专属觉醒卡", res_a2["content"][0]["text"])
            self.assertEqual(svc.store.card("1057020972", ur_card.card_id).issued, 1)

            # 4) Player B at pity=39 CAN still draw copy 2/3 of the UR
            with svc.store._connect() as conn:
                conn.execute(
                    "INSERT INTO players (group_id, owner_id, draw_date, draws_today, total, pity, name) VALUES (?, ?, '', 0, 39, 39, '玩家B')",
                    ("1057020972", "qq_2002"),
                )
            res_b = asyncio.run(
                svc.handle_action(
                    {"action": "draw"},
                    channel="qq:group:1057020972",
                    actor_id="2002",
                    actor_name="玩家B",
                    is_master=False,
                )
            )
            self.assertIn("神级名场面", res_b["content"][0]["text"])
            self.assertEqual(svc.store.card("1057020972", ur_card.card_id).issued, 2)

    def test_portrait_aliases_uid_and_no_dev_paren_hijack(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "portraits"
            for name in ("临雀", "柚子", "suakitsu", "遇健", "遇健_女版", "Lami", "Yuki", "幽夜", "卡咔"):
                (pdir / name).mkdir(parents=True)
                (pdir / name / "01.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            (pdir / "aliases.yaml").write_text(
                """# 人物立绘别名索引
aliases:
  临雀: ["雀雀", "临雀。", "2388389247"]
  遇健_女版: ["轩宝", "L.轩宝-遇健", "封心不再爱907-遇健", "2364852749"]
  遇健: ["遇健男版", "遇健_男版"]
  Yuki: ["yuki", "3580583831"]
  幽夜: ["幽夜魅魔姬", "3828104223"]
  柚子: ["yuzi", "小柚子", "3944787845"]
  suakitsu: ["2269039486"]
  卡咔: ["狐", "狐狐", "2700844862"]
  Lami:
    - lami
    - "3899129921"
""",
                encoding="utf-8",
            )
            client = amkr.AMKRClient(base_url="", api_key="", portraits_dir=pdir)
            svc = server.GachaService(
                data_dir=Path(tmp) / "gacha",
                home_dir=Path(tmp) / "home",
                state_db=Path(tmp) / "state.db",
                portraits_dir=pdir,
                amkr=client,
                webhook_url="",
            )

            # Nested developer parens must NOT hijack BOT portraits to their developer
            self.assertEqual(svc._find_portrait("yuzi(BOT 柚子（suakitsu开发）)", uid="qq_3944787845").parent.name, "柚子")
            self.assertEqual(svc._find_portrait("yuzi(BOT 柚子（suakitsu开发）)").parent.name, "柚子")
            self.assertIsNone(svc._find_portrait("日暮(BOT 日暮（临雀开发）)", uid="qq_2372447549"))
            self.assertIsNone(svc._find_portrait("雨落丶(BOT 小雫（suakitsu开发）)", uid="qq_850931607"))
            self.assertIsNone(svc._find_portrait("Sayora(BOT Sayo（临雀）)", uid="qq_2162967779"))

            # Alias & UID overrides default variant correctly
            self.assertEqual(svc._find_portrait("L.轩宝-遇健", uid="2364852749").parent.name, "遇健_女版")
            self.assertEqual(svc._find_portrait("L.轩宝-遇健").parent.name, "遇健_女版")
            self.assertEqual(svc._find_portrait("伊伊(BOT 伊伊)", uid="3899129921").parent.name, "Lami")
            self.assertEqual(svc._find_portrait("BOT yuki(BOT yuki（池宇健开发）)").parent.name, "Yuki")
            self.assertEqual(svc._find_portrait("幽夜魅魔姬(BOT 幽夜（拥晚星）)").parent.name, "幽夜")
            self.assertEqual(svc._find_portrait("BOT 卡咔（无妄开发）").parent.name, "卡咔")
            self.assertEqual(svc._find_portrait("临雀\u2067 （月白开发）").parent.name, "临雀")

    def test_slash_captions_mentions_resolve_person_mood_grace_and_actor_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_db = root / "state.db"
            _seed_state_db(state_db, "1057020972")

            class _MoodAMKR:
                configured = True

                def find_portrait(self, name: str):
                    return None

                async def chat(self, sys_p: str, usr_p: str, timeout: float = 90.0) -> str:
                    return json.dumps(
                        {
                            "title": "新心情称号",
                            "skill_name": "心情技",
                            "skill_text": "心情好时触发。",
                            "note": "随手画的喵",
                        },
                        ensure_ascii=False,
                    )

            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=root / "home",
                state_db=state_db,
                portraits_dir=root / "portraits",
                amkr=_MoodAMKR(),
                rng=random.Random(9),
                webhook_url="",
            )
            now = datetime.now(timezone.utc)
            now_iso = now.isoformat()
            c1 = svc.store.add_card(
                group_id="1057020972",
                subject_id="qq_2388389247",
                subject_name="临雀",
                subject_uid="2388389247",
                rarity="R",
                title="常驻称号",
                skill_name="常驻技",
                skill_text="常驻效果。",
                note="常驻批注",
                stats={"话痨": 80, "夜行": 50, "情绪": 50, "默契": 90, "资历": 50},
                now=now_iso,
                kind=KIND_MEMBER,
            )
            c2 = svc.store.add_card(
                group_id="1057020972",
                subject_id="qq_737337230",
                subject_name="池宇健",
                subject_uid="737337230",
                rarity="R",
                title="池的称号",
                skill_name="池的技能",
                skill_text="池的效果。",
                note="池的批注",
                stats={"话痨": 80, "夜行": 50, "情绪": 50, "默契": 90, "资历": 50},
                now=now_iso,
                kind=KIND_MEMBER,
            )

            # 1) Invalid non-QQ actor_id rejected without polluting players table
            bad = asyncio.run(
                svc.handle_action(
                    {"action": "draw"},
                    channel="qq:group:1057020972",
                    actor_id="gacha",
                    actor_name="gacha",
                    is_master=False,
                )
            )
            self.assertTrue(bad.get("isError"))
            with svc.store._connect() as conn:
                cnt = conn.execute("SELECT COUNT(*) FROM players WHERE owner_id = 'gacha'").fetchone()[0]
            self.assertEqual(cnt, 0)

            # 2) resolve_person queries players.owner_id cleanly (for a user only present in players)
            svc.store.remember_name("1057020972", "qq_555555", "只存在于玩家表的人")
            resolved = members.resolve_person(svc.store, None, "1057020972", "只存在于玩家表")
            self.assertEqual(resolved, ("qq_555555", "只存在于玩家表的人"))

            # 3) _mint_mood skips recently minted R cards (within 7d grace) and mints once old enough
            orig_min_msg = server.MIN_MESSAGES
            server.MIN_MESSAGES = 5
            try:
                asyncio.run(svc._mint_mood("1057020972"))
                self.assertEqual([c for c in svc.store.cards("1057020972") if c.kind == KIND_MOOD], [])
                old_iso = (now - timedelta(days=10)).isoformat()
                with svc.store._connect() as conn:
                    conn.execute("UPDATE cards SET minted_at = ? WHERE card_id = ?", (old_iso, c1.card_id))
                asyncio.run(svc._mint_mood("1057020972"))
                moods = [c for c in svc.store.cards("1057020972") if c.kind == KIND_MOOD]
                self.assertEqual(len(moods), 1)
                self.assertEqual(moods[0].subject_id, "qq_2388389247")
            finally:
                server.MIN_MESSAGES = orig_min_msg

            # 4) /slash draw, star (to 3★), and trade (extracts mentions, hides internal prompt)
            orig_svc, orig_tok = server.service, server.TOKEN
            server.service = svc
            server.TOKEN = "tok-p0"
            try:
                def call_slash(cmd: str, uid: str, name: str):
                    hdrs = {
                        "Authorization": "Bearer tok-p0",
                        "X-Albedo-Channel": "qq:group:1057020972",
                        "X-Albedo-Actor-Id": uid,
                        "X-Albedo-Actor": name,
                        "X-Albedo-Master": "false",
                    }
                    resp = asyncio.run(server.handle_slash(_FakeRequest({"text": cmd}, hdrs)))
                    return resp.status_code, json.loads(resp.body.decode("utf-8"))

                # Pre-grant cards to alice so draw yields a duplicate with actionable /升星 hint + milestone
                svc.store.grant(group_id="1057020972", owner_id="qq_3001", card_id=c1.card_id, now=now_iso)
                svc.store.grant(group_id="1057020972", owner_id="qq_3001", card_id=c2.card_id, now=now_iso)
                svc.store.grant(group_id="1057020972", owner_id="qq_3001", card_id=moods[0].card_id, now=now_iso)
                code, sres = call_slash("/抽卡", "3001", "Alice")
                self.assertEqual(code, 200)
                self.assertEqual(len(sres["images"]), 1)
                self.assertIn("/升星", sres["text"])
                self.assertIn("🏆", sres["text"])

                # Star up to 3★ via /slash surfaces max-star FX/shards hint (no /觉醒)
                svc.store.grant(group_id="1057020972", owner_id="qq_3001", card_id=c1.card_id, now=now_iso)
                svc.store.grant(group_id="1057020972", owner_id="qq_3001", card_id=c1.card_id, now=now_iso)
                svc.store.star_up(group_id="1057020972", owner_id="qq_3001", card_id=c1.card_id, note="二星")
                code, sres = call_slash(f"/升星 {c1.no}", "3001", "Alice")
                self.assertEqual(code, 200)
                self.assertEqual(len(sres["images"]), 1)
                self.assertIn("已满星", sres["text"])
                self.assertNotIn("/觉醒", sres["text"])

                # Trade via /slash puts target QQ in mentions and strips internal prompt line
                svc.store.remember_name("1057020972", "qq_3002", "Bob")
                svc.store.grant(group_id="1057020972", owner_id="qq_3002", card_id=c2.card_id, now=now_iso)
                code, sres = call_slash(f"/交换 Bob {c1.no} {c2.no}", "3001", "Alice")
                self.assertEqual(code, 200)
                self.assertEqual(sres["mentions"], ["3002"])
                self.assertNotIn("可 @ 对方 QQ", sres["text"])
                self.assertIn("换卡提议已发出", sres["text"])
            finally:
                server.service = orig_svc
                server.TOKEN = orig_tok

    def test_v2_legacy_s0_migration_prunes_unowned_keeps_owned_readonly_and_creates_core(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=root / "home",
                state_db=root / "state.db",
                portraits_dir=root / "portraits",
                rng=random.Random(11),
                webhook_url="",
            )
            now_iso = datetime.now(timezone.utc).isoformat()
            c_owned_1 = svc.store.add_card(
                group_id="1057020972", subject_id="qq_1001", subject_name="老群友A", subject_uid="1001",
                rarity="R", title="一期卡A", skill_name="技A", skill_text="效果A", note="注A",
                stats={"话痨": 60}, now=now_iso, kind=KIND_MEMBER,
            )
            c_owned_2 = svc.store.add_card(
                group_id="1057020972", subject_id="qq_1002", subject_name="老群友B", subject_uid="1002",
                rarity="SR", title="一期心情B", skill_name="技B", skill_text="效果B", note="注B",
                stats={"话痨": 70}, now=now_iso, kind=KIND_MOOD,
            )
            c_unowned_1 = svc.store.add_card(
                group_id="1057020972", subject_id="qq_1003", subject_name="没人抽到的C", subject_uid="1003",
                rarity="R", title="一期卡C", skill_name="技C", skill_text="效果C", note="注C",
                stats={"话痨": 20}, now=now_iso, kind=KIND_MEMBER,
            )
            c_unowned_2 = svc.store.add_card(
                group_id="1057020972", subject_id="qq_1004", subject_name="没人抽到的D", subject_uid="1004",
                rarity="SR", title="一期心情D", skill_name="技D", skill_text="效果D", note="注D",
                stats={"话痨": 20}, now=now_iso, kind=KIND_MOOD,
            )
            svc.store.grant(group_id="1057020972", owner_id="qq_2001", card_id=c_owned_1.card_id, now=now_iso)
            svc.store.grant(group_id="1057020972", owner_id="qq_2001", card_id=c_owned_1.card_id, now=now_iso)
            svc.store.star_up(group_id="1057020972", owner_id="qq_2001", card_id=c_owned_1.card_id, note="保留悄悄话")
            svc.store.grant(group_id="1057020972", owner_id="qq_2002", card_id=c_owned_2.card_id, now=now_iso)

            rep = svc.store.migrate_legacy_to_v2("1057020972", now_iso)
            self.assertTrue(rep["migrated"])
            self.assertEqual(rep["kept"], 2)
            self.assertEqual(rep["pruned"], 2)

            s0 = svc.store.deck_by_slug("1057020972", "s0")
            core = svc.store.deck_by_slug("1057020972", "core")
            self.assertIsNotNone(s0)
            self.assertIsNotNone(core)
            self.assertEqual(s0.status, DECK_STATUS_ARCHIVED)
            self.assertEqual(s0.style, "legacy_classic")
            self.assertEqual(core.status, DECK_STATUS_OPEN)
            self.assertTrue(core.is_default)

            # Unowned cards pruned; owned cards preserved intact with stars & notes
            self.assertIsNone(svc.store.card("1057020972", c_unowned_1.card_id))
            self.assertIsNone(svc.store.card("1057020972", c_unowned_2.card_id))
            kept_1 = svc.store.owned("1057020972", "qq_2001", c_owned_1.card_id)
            self.assertIsNotNone(kept_1)
            self.assertEqual(kept_1.stars, 2)
            self.assertEqual(kept_1.notes, ["保留悄悄话"])

            # S0 is archived: cannot be drawn, CAN be viewed via /图鉴 s0 and /卡
            self.assertEqual(svc.store.drawable_cards("1057020972", deck_id=s0.deck_id), [])
            draw_s0 = asyncio.run(
                svc.handle_action(
                    {"action": "draw", "deck": "s0"},
                    channel="qq:group:1057020972", actor_id="2001", actor_name="玩家A", is_master=False,
                )
            )
            self.assertIn("绝版归档", draw_s0["content"][0]["text"])
            col_s0 = asyncio.run(
                svc.handle_action(
                    {"action": "collection", "deck": "s0"},
                    channel="qq:group:1057020972", actor_id="2001", actor_name="玩家A", is_master=False,
                )
            )
            self.assertIn("1/2", col_s0["content"][0]["text"])
            self.assertIn("S0 · 创世典藏", col_s0["content"][0]["text"])

            # Second migration call is idempotent
            rep2 = svc.store.migrate_legacy_to_v2("1057020972", now_iso)
            self.assertFalse(rep2["migrated"])

    def test_v2_live_core_pool_dormancy_persona_ssr_and_bot_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_db = root / "state.db"
            _seed_state_db(state_db, "1057020972")
            cfg_path = root / "config.yaml"
            cfg_path.write_text(
                "napcat:\n  known_bot_ids:\n    - \"3580583831\" # BOT yuki\n",
                encoding="utf-8",
            )
            known_bots = members.load_known_bot_ids(cfg_path)
            self.assertIn("qq_3580583831", known_bots)
            self.assertTrue(members.is_bot_member("3580583831", "Yuki", known_bot_ids=known_bots))
            self.assertTrue(members.is_bot_member("999999", "BOT 柚子（suakitsu开发）", known_bot_ids=known_bots))
            # Human devs with `（xxx开发）` must NOT be misclassified as bots
            self.assertFalse(members.is_bot_member("2388389247", "临雀 （月白开发）", known_bot_ids=known_bots))
            self.assertFalse(members.is_bot_member("2624538603", "池宇健（Yuki 开发）", known_bot_ids=known_bots))

            # Seed 月白's memory/people/*.md notes:
            # - qq_1776739023 spoke only 4 times in this group (< min_messages=5) -> STILL minted via memory note!
            # - qq_9999999999 is in acquaintances.md but NEVER spoke in this group -> MUST NOT leak across groups!
            people_dir = root / "people"
            people_dir.mkdir(parents=True, exist_ok=True)
            (people_dir / "acquaintances.md").write_text(
                "# 群友印象\n"
                "- **冬柿** (QQ 1776739023)：群里爱玩鸣潮和抽卡的小伙伴，经常关心活动时间。\n"
                "- **外群路人** (QQ 9999999999)：另一个群的朋友，从没在本群发过言。\n",
                encoding="utf-8",
            )
            with sqlite3.connect(state_db) as _c:
                _now_utc = datetime.now(timezone.utc)
                for _i in range(4):
                    _ts = (_now_utc - timedelta(minutes=30 - _i * 3)).isoformat().replace("+00:00", "Z")
                    _c.execute(
                        "INSERT INTO events (id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (f"e-mem-{_i}", "qq", "qq:group:1057020972", "user", "1776739023", "冬柿", "message", f"今天鸣潮抽卡手气怎么样呀 {_i}", "[]", _ts),
                    )
                _c.commit()

            seen_prompts: list[str] = []

            class _V2CoreAMKR:
                configured = True

                def find_portrait(self, name: str):
                    return None

                async def chat(self, sys_p: str, usr_p: str, timeout: float = 90.0) -> str:
                    seen_prompts.append(usr_p)
                    return json.dumps(
                        {
                            "title": "热梗实录人",
                            "quote_line": 0,
                            "tags": ["话痨担当", "热梗制造"],
                            "skill_name": "梗王发动",
                            "skill_text": "每次冒泡自动带火全群讨论。",
                            "note": "天天冒泡真精神喵！",
                        },
                        ensure_ascii=False,
                    )

            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=root / "home",
                state_db=state_db,
                config_path=cfg_path,
                people_dir=people_dir,
                portraits_dir=root / "portraits",
                amkr=_V2CoreAMKR(),
                webhook_url="",
            )
            now = datetime.now(timezone.utc)
            res = asyncio.run(
                curator.sync_core_pool(
                    svc, "1057020972", now=now, mint_limit=6, min_messages=5, min_lines=4
                )
            )
            # 3 active speakers + 1 quieter familiar member in memory/people (外群路人 excluded!)
            self.assertEqual(res["minted"], 4)
            core = svc.store.deck_by_slug("1057020972", "core")
            cards = svc.store.cards("1057020972", deck_id=core.deck_id)
            # Core deck MUST contain strictly R member cards ONLY (no SSR/UR)
            self.assertEqual(len(cards), 4)
            self.assertTrue(all(c.rarity == "R" and c.kind == KIND_MEMBER for c in cards))
            self.assertIn("qq_1776739023", {c.subject_id for c in cards})
            self.assertNotIn("qq_9999999999", {c.subject_id for c in cards})
            self.assertTrue(any("月白对 TA 的人物记忆印象：群里爱玩鸣潮" in p for p in seen_prompts))
            self.assertTrue(all(c.quote for c in cards))
            self.assertTrue(all(len(c.tags) == 2 for c in cards))

            # Add an inactive member card into core -> next sync marks it dormant
            ghost = svc.store.add_card(
                group_id="1057020972", subject_id="qq_888888", subject_name="潜水员", subject_uid="888888",
                rarity="R", title="远古潜水员", skill_name="隐身", skill_text="长期不说话。", note="快冒泡",
                stats={}, now=now.isoformat(), kind=KIND_MEMBER, deck_id=core.deck_id,
            )
            res2 = asyncio.run(
                curator.sync_core_pool(svc, "1057020972", now=now, mint_limit=0, min_messages=5, min_lines=4)
            )
            self.assertEqual(res2["slept"], 1)
            self.assertTrue(svc.store.card("1057020972", ghost.card_id).dormant)
            self.assertNotIn(ghost.card_id, {c.card_id for c in svc.store.drawable_cards("1057020972", deck_id=core.deck_id)})

    def test_v2_six_themes_deck_curation_warmup_organic_mint_special_and_forgiving_slash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_db = root / "state.db"
            _seed_state_db(state_db, "1057020972")
            # Add a 4th active speaker so organic_deck_beat's >=4 active-speaker guard passes
            with sqlite3.connect(state_db) as _c:
                _now_utc = datetime.now(timezone.utc)
                for _i in range(9):
                    _ts = (_now_utc - timedelta(seconds=180 - _i * 10)).isoformat().replace("+00:00", "Z")
                    _c.execute(
                        "INSERT INTO events (id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (f"e-4th-{_i}", "qq", "qq:group:1057020972", "user", "2364852749", "L.轩宝-遇健", "message", f"我也在跟大家聊第 {_i} 个元旦话题呀！", "[]", _ts),
                    )
                _c.commit()
            home_dir = root / "home"
            home_dir.mkdir(parents=True, exist_ok=True)
            sample_art = home_dir / "co_created.png"
            buf = BytesIO()
            Image.new("RGB", (96, 96), (220, 140, 120)).save(buf, format="PNG")
            fake_png = buf.getvalue()
            sample_art.write_bytes(fake_png)

            webhooks: list[tuple[str, str]] = []

            class _CuratorAMKR:
                configured = True
                image_calls = 0

                def find_portrait(self, name: str):
                    return None

                async def chat(self, sys_p: str, usr_p: str, timeout: float = 90.0) -> str:
                    return json.dumps(
                        {
                            "title": "跨年贺岁卡",
                            "quote_line": 0,
                            "tags": ["元旦限定", "跨年FLAG"],
                            "skill_name": "新年开运",
                            "skill_text": "跨年钟声敲响时自动立下三个新目标。",
                            "note": "新年快乐喵！",
                            "scene": "红金烟火下闪闪发光的新年御守道具",
                        },
                        ensure_ascii=False,
                    )

                async def generate_image(self, prompt: str, reference_paths=None) -> bytes:
                    self.image_calls += 1
                    return fake_png

            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=home_dir,
                state_db=state_db,
                portraits_dir=root / "portraits",
                amkr=_CuratorAMKR(),
                webhook_url="http://mock.local/event",
            )

            async def _capture_webhook(*, group_id: str, content: str) -> None:
                webhooks.append((group_id, content))

            svc._notify_webhook = _capture_webhook

            # 1) All 6 distinct HTML/CSS themes build cleanly without 5-stat bars
            dummy_card = svc.store.add_card(
                group_id="1057020972", subject_id="qq_2388389247", subject_name="临雀", subject_uid="2388389247",
                rarity="SSR", title="跨年重构大师", skill_name="零点上线", skill_text="跨年夜一口气合完三个大 PR。",
                note="快去吃饺子喵！", stats={"话痨": 99}, now=datetime.now(timezone.utc).isoformat(),
                quote="今天不重构完不睡觉！", tags=["元旦限定", "排坑"],
            )
            for style_key in renderer.STYLE_CATALOG:
                d_stub = svc.store.create_deck(
                    group_id="999999", slug=f"st-{style_key}", name=f"测试-{style_key}",
                    style=style_key, now=datetime.now(timezone.utc).isoformat(),
                )
                doc = renderer_themes.build_card_html(dummy_card, deck=d_stub, deck_total=10, stars=3)
                self.assertIn("跨年重构大师", doc)
                self.assertIn("今天不重构完不睡觉！", doc)
                self.assertNotIn("话痨", doc)
                col_doc = renderer_themes.build_collection_html(
                    owner_name="临雀", owned=[], pool=[dummy_card], persona_name="月白", deck=d_stub
                )
                self.assertIn(f"测试-{style_key}", col_doc)

            # 2) 月白 (actor_id="gacha") creates a festive_seal deck with mixed rarity/types
            res_create = asyncio.run(
                svc.handle_action(
                    {
                        "action": "deck_create",
                        "name": "2027 元旦贺岁集",
                        "subtitle": "跨年许愿与年度热梗",
                        "theme": "2027 跨年贺岁与群友年度 FLAG",
                        "slug": "2027-newyear",
                        "style": "festive_seal",
                        "cards": [
                            {"card_type": "member", "rarity": "R", "related_ids": ["qq_2388389247"], "related_names": ["临雀"], "angle": "元旦不加班"},
                            {"card_type": "duo", "rarity": "SR", "related_ids": ["qq_2388389247", "qq_737337230"], "related_names": ["临雀", "池宇健"], "angle": "排坑拍档"},
                            {"card_type": "relic", "rarity": "SR", "related_ids": ["qq_737337230"], "related_names": ["池宇健"], "angle": "树莓派圣遗物"},
                            {"card_type": "special", "rarity": "SSR", "related_ids": ["qq_2269039486"], "related_names": ["suakitsu"], "angle": "元旦头奖"},
                        ],
                    },
                    channel="qq:group:1057020972",
                    actor_id="gacha",
                    actor_name="月白",
                    is_master=False,
                )
            )
            self.assertIn("卡组创建成功", res_create["content"][0]["text"])
            # Ensure sensor:gacha actor_id='gacha' never pollutes players table
            with sqlite3.connect(root / "gacha" / "gacha.db") as _gc:
                self.assertEqual(
                    _gc.execute("SELECT COUNT(*) FROM players WHERE group_id='1057020972'").fetchone()[0],
                    0,
                )
            ny_deck = svc.store.deck_by_slug("1057020972", "2027-newyear")
            self.assertIsNotNone(ny_deck)
            self.assertEqual(ny_deck.status, DECK_STATUS_WARMING)
            self.assertEqual(svc.store.pending_deck_art_count("1057020972", ny_deck.deck_id), 2)

            # Art beat paints the 2 art jobs (relic + SSR) and auto-promotes deck warming -> open + webhook!
            asyncio.run(svc.art_beat())
            self.assertEqual(svc.store.deck("1057020972", ny_deck.deck_id).status, DECK_STATUS_WARMING)
            asyncio.run(svc.art_beat())
            ny_after = svc.store.deck("1057020972", ny_deck.deck_id)
            self.assertEqual(ny_after.status, DECK_STATUS_OPEN)
            self.assertTrue(ny_after.is_default)
            self.assertTrue(any("2027 元旦贺岁集" in msg for _, msg in webhooks))

            # 3) deck_list (unified pool probability table) & deck_switch retirement notice
            dl = asyncio.run(
                svc.handle_action(
                    {"action": "deck_list"},
                    channel="qq:group:1057020972", actor_id="2269039486", actor_name="suakitsu", is_master=False,
                )
            )
            self.assertIn("2027 元旦贺岁集", dl["content"][0]["text"])
            self.assertIn("全池综合出率", dl["content"][0]["text"])
            sw = asyncio.run(
                svc.handle_action(
                    {"action": "deck_switch", "deck": "2027-newyear"},
                    channel="qq:group:1057020972", actor_id="2269039486", actor_name="suakitsu", is_master=False,
                )
            )
            self.assertIn(ny_after.style, renderer.ACTIVE_LAYOUTS)
            self.assertTrue(ny_after.style_config.get("bespoke"))
            self.assertTrue(ny_after.style_id)
            self.assertIn("统一抽取", sw["content"][0]["text"])
            self.assertIn("2027-newyear", sw["content"][0]["text"])

            # 4) mint_special registers a co-created artwork card into the deck
            sp = asyncio.run(
                svc.handle_action(
                    {
                        "action": "mint_special",
                        "deck": "2027-newyear",
                        "title": "四季神明狐狐",
                        "skill_name": "四季流转",
                        "skill_text": "群友共创的高光画作，全群欣赏值拉满。",
                        "note": "超好看的共创作品喵！",
                        "rarity": "UR",
                        "related_ids": ["1419825488"],
                        "related_names": ["无妄生欢"],
                        "image_path": "~/co_created.png",
                    },
                    channel="qq:group:1057020972", actor_id="2388389247", actor_name="临雀", is_master=True,
                )
            )
            self.assertIn("特典卡收录成功", sp["content"][0]["text"])
            self.assertIn("~/gacha_renders/special_", sp["content"][0]["text"])

            # 5) organic_deck_beat wakes 月白 with topic digest and respects cooldown
            # First seal the existing themed deck? Note organic only blocks on existing `source='organic'` open decks,
            # so `source='curated'` does not block organic emergence!
            webhooks.clear()
            fired = asyncio.run(curator.organic_deck_beat(svc, "1057020972", now=datetime.now(timezone.utc)))
            self.assertTrue(fired)
            self.assertTrue(any("图鉴自然生长灵感巡检" in msg for _, msg in webhooks))
            # Immediately calling again respects 14-day cooldown
            fired2 = asyncio.run(curator.organic_deck_beat(svc, "1057020972", now=datetime.now(timezone.utc)))
            self.assertFalse(fired2)

            # 6) Forgiving slash command parser
            self.assertEqual(server.parse_slash_command("/升星16"), {"action": "star", "card": "16"})
            self.assertEqual(server.parse_slash_command("/升星013"), {"action": "star", "card": "013"})
            self.assertIsNone(server.parse_slash_command("/觉醒"))
            self.assertIsNone(server.parse_slash_command("/觉醒6"))
            self.assertIsNone(server.parse_slash_command("/觉醒 6"))
            self.assertEqual(server.parse_slash_command("/卡44"), {"action": "view", "card": "44"})
            self.assertEqual(server.parse_slash_command("/我的卡 44"), {"action": "view", "card": "44"})
            self.assertEqual(server.parse_slash_command("/重铸 我的卡"), {"action": "remint", "card": ""})
            self.assertEqual(server.parse_slash_command("/次数"), {"action": "charges"})
            self.assertEqual(server.parse_slash_command("/抽卡次数"), {"action": "charges"})
            self.assertEqual(server.parse_slash_command("/我的次数"), {"action": "charges"})
            self.assertEqual(server.parse_slash_command("/抽卡 次数"), {"action": "charges"})
            self.assertEqual(server.parse_slash_command("/抽卡 查询"), {"action": "charges"})
            self.assertEqual(server.parse_slash_command("/抽卡 概率"), {"action": "deck_list", "scope": "open"})
            self.assertEqual(server.parse_slash_command("/抽卡 卡池"), {"action": "deck_list", "scope": "open"})
            self.assertEqual(server.parse_slash_command("/卡组"), {"action": "deck_list", "scope": "open"})
            self.assertEqual(server.parse_slash_command("/卡组 概率"), {"action": "deck_list", "scope": "open"})
            self.assertEqual(server.parse_slash_command("/卡组 全部"), {"action": "deck_list", "scope": "all", "page": 1})
            self.assertEqual(server.parse_slash_command("/卡组 全部 2"), {"action": "deck_list", "scope": "all", "page": 2})
            self.assertEqual(server.parse_slash_command("/卡组2"), {"action": "collection", "deck": "2"})
            self.assertEqual(server.parse_slash_command("/卡组 切换 2"), {"action": "deck_switch", "deck": "2"})
            self.assertEqual(server.parse_slash_command("/图鉴 s0"), {"action": "collection", "deck": "s0"})
            self.assertEqual(server.parse_slash_command("/图鉴 s0 2"), {"action": "collection", "deck": "s0", "page": 2})
            self.assertEqual(server.parse_slash_command("/图鉴 缺"), {"action": "collection", "filter": "missing"})
            self.assertEqual(server.parse_slash_command("/图鉴 可升星"), {"action": "collection", "filter": "upgradable"})
            self.assertEqual(server.parse_slash_command("/图鉴 元旦 缺 2"), {"action": "collection", "deck": "元旦", "filter": "missing", "page": 2})
            self.assertEqual(server.parse_slash_command("/卡 元旦 3"), {"action": "view", "deck": "元旦", "card": "3"})
            self.assertEqual(
                server.parse_slash_command("/换卡 COPY 29 11"),
                {"action": "trade", "target": "COPY", "card": "29", "want_card": "11"},
            )

    def test_v2_silent_three_bucket_charges_regen_chat_interact_priority_and_query(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_db = root / "state.db"
            conn = sqlite3.connect(state_db)
            conn.execute(
                """
                CREATE TABLE events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    id TEXT UNIQUE,
                    source TEXT,
                    channel TEXT,
                    role TEXT,
                    actor_id TEXT,
                    actor_name TEXT,
                    kind TEXT,
                    content TEXT,
                    media_json TEXT,
                    ts TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE audit_turns (
                    trace_id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL DEFAULT 'turn',
                    source TEXT NOT NULL DEFAULT '',
                    trigger_kind TEXT NOT NULL DEFAULT '',
                    channel TEXT NOT NULL DEFAULT '',
                    actor_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'ok',
                    sent_count INTEGER NOT NULL DEFAULT 0,
                    started_at TEXT NOT NULL
                )
                """
            )
            # Pre-launch old message & interaction must NEVER be backfilled
            t0 = datetime(2026, 12, 20, 2, 0, 0, tzinfo=timezone.utc)  # 2026-12-20 10:00 CST
            pre_ts = (t0 - timedelta(days=1)).isoformat().replace("+00:00", "Z")
            conn.execute(
                "INSERT INTO events (id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("pre-1", "qq", "qq:group:1057020972", "user", "2388389247", "临雀", "message", "上线前的历史消息", "[]", pre_ts),
            )
            conn.execute(
                "INSERT INTO audit_turns (trace_id, kind, source, trigger_kind, channel, actor_id, status, sent_count, started_at) VALUES (?,?,?,?,?,?,?,?,?)",
                ("pre-t1", "turn", "qq", "message", "qq:group:1057020972", "2388389247", "ok", 1, pre_ts),
            )
            conn.commit()
            conn.close()

            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=root / "home",
                state_db=state_db,
                portraits_dir=root / "portraits",
            )
            svc.store.ensure_charges_enabled_at("1057020972", t0.isoformat())
            c1 = svc.store.add_card(
                group_id="1057020972", subject_id="qq_737337230", subject_name="池宇健", subject_uid="737337230",
                rarity="R", title="测试卡", skill_name="测试", skill_text="测试技能。", note="喵",
                stats={}, now=t0.isoformat(),
            )

            # 1) Initial sync at t0: starts full 3/3 regen, 0/5 chat, 0/5 interact (pre-launch ignored!)
            st0 = svc._sync_player_charges("1057020972", "qq_2388389247", now=t0, name="临雀")
            self.assertEqual((st0.regen, st0.daily_chat, st0.bot_interact, st0.total), (3, 0, 0, 3))
            self.assertEqual(st0.regen_anchor_at, "")

            # 2) Spend 3 draws -> all 3 come from regen; timer starts on first drop (3 -> 2) at t0
            for i in range(3):
                _, bucket, rem = svc.store.record_draw(
                    group_id="1057020972", owner_id="qq_2388389247", card=c1,
                    pity_after=i + 1, now=(t0 + timedelta(minutes=i * 10)).isoformat(), name="临雀",
                )
                self.assertEqual(bucket, "regen")
            self.assertEqual(rem.total, 0)
            self.assertEqual(charges.parse_utc(rem.regen_anchor_at), t0)

            # 3) +5h59m: still 0/3; +6h00m: 1/3; +18h00m: capped at 3/3 and timer stops
            st_559 = svc._sync_player_charges("1057020972", "qq_2388389247", now=t0 + timedelta(hours=5, minutes=59))
            self.assertEqual(st_559.regen, 0)
            st_600 = svc._sync_player_charges("1057020972", "qq_2388389247", now=t0 + timedelta(hours=6))
            self.assertEqual(st_600.regen, 1)
            st_24 = svc._sync_player_charges("1057020972", "qq_2388389247", now=t0 + timedelta(hours=24))
            self.assertEqual(st_24.regen, 3)
            self.assertEqual(st_24.regen_anchor_at, "")

            # 4) Daily first speech & daily first 月白 interaction (ignoring slash commands & silent turns)
            with sqlite3.connect(state_db) as c:
                # Slash command on Day 0 must NOT grant daily_chat
                c.execute(
                    "INSERT INTO events (id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    ("slash-d0", "qq", "qq:group:1057020972", "user", "2388389247", "临雀", "message", "/次数", "[]", (t0 + timedelta(minutes=5)).isoformat().replace("+00:00", "Z")),
                )
                # Silent turn & slash turn must NOT grant bot_interact
                c.execute(
                    "INSERT INTO audit_turns (trace_id, kind, source, trigger_kind, channel, actor_id, status, sent_count, started_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    ("t-silent", "turn", "qq", "message", "qq:group:1057020972", "2388389247", "silent", 0, (t0 + timedelta(minutes=6)).isoformat().replace("+00:00", "Z")),
                )
                c.execute(
                    "INSERT INTO audit_turns (trace_id, kind, source, trigger_kind, channel, actor_id, status, sent_count, started_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    ("t-slash", "slash", "qq", "message", "qq:group:1057020972", "2388389247", "ok", 1, (t0 + timedelta(minutes=7)).isoformat().replace("+00:00", "Z")),
                )
                c.commit()

            st_after_noise = svc._sync_player_charges("1057020972", "qq_2388389247", now=t0 + timedelta(hours=24))
            self.assertEqual((st_after_noise.daily_chat, st_after_noise.bot_interact), (0, 0))

            # Add 6 days of real messages (multiple per day) and 6 days of real interactions -> both cap cleanly at 5!
            with sqlite3.connect(state_db) as c:
                for day_off in range(1, 7):
                    dt_day = t0 + timedelta(days=day_off)
                    for msg_i in range(3):
                        ts_m = (dt_day + timedelta(minutes=msg_i * 15)).isoformat().replace("+00:00", "Z")
                        c.execute(
                            "INSERT INTO events (id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (f"chat-d{day_off}-{msg_i}", "qq", "qq:group:1057020972", "user", "2388389247", "临雀", "message", "早安呀大家", "[]", ts_m),
                        )
                    for int_i in range(2):
                        ts_i = (dt_day + timedelta(minutes=30 + int_i * 5)).isoformat().replace("+00:00", "Z")
                        c.execute(
                            "INSERT INTO audit_turns (trace_id, kind, source, trigger_kind, channel, actor_id, status, sent_count, started_at) VALUES (?,?,?,?,?,?,?,?,?)",
                            (f"int-d{day_off}-{int_i}", "turn", "qq", "poke" if int_i else "message", "qq:group:1057020972", "2388389247", "ok", 1, ts_i),
                        )
                c.commit()

            t_day6 = t0 + timedelta(days=6, hours=2)
            st_capped = svc._sync_player_charges("1057020972", "qq_2388389247", now=t_day6)
            self.assertEqual((st_capped.regen, st_capped.daily_chat, st_capped.bot_interact, st_capped.total), (3, 5, 5, 13))

            # 5) Verify spend priority: regen(3) -> daily_chat(5) -> bot_interact(5)
            buckets_spent = []
            for k in range(13):
                _, b, _ = svc.store.record_draw(
                    group_id="1057020972", owner_id="qq_2388389247", card=c1,
                    pity_after=k, now=(t_day6 + timedelta(seconds=k)).isoformat(), name="临雀",
                )
                buckets_spent.append(b)
            self.assertEqual(buckets_spent, ["regen"] * 3 + ["daily_chat"] * 5 + ["bot_interact"] * 5)
            with self.assertRaises(server.NoCharges):
                svc.store.record_draw(
                    group_id="1057020972", owner_id="qq_2388389247", card=c1,
                    pity_after=13, now=(t_day6 + timedelta(seconds=20)).isoformat(), name="临雀",
                )

            # 6) Running turn credited immediately only via MCP (`include_running=True`), NOT via `/slash`
            t_day7 = t0 + timedelta(days=7, hours=1)
            with sqlite3.connect(state_db) as c:
                c.execute(
                    "INSERT INTO audit_turns (trace_id, kind, source, trigger_kind, channel, actor_id, status, sent_count, started_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    ("int-d7-running", "turn", "qq", "message", "qq:group:1057020972", "2388389247", "running", 0, (t_day7 - timedelta(seconds=10)).isoformat().replace("+00:00", "Z")),
                )
                c.commit()
            st_slash = svc._sync_player_charges("1057020972", "qq_2388389247", now=t_day7, include_running=False)
            self.assertEqual(st_slash.bot_interact, 0)
            st_mcp = svc._sync_player_charges("1057020972", "qq_2388389247", now=t_day7, include_running=True)
            self.assertEqual(st_mcp.bot_interact, 1)

            # 7) Compact query output format via `/次数` slash endpoint
            orig_service = server.service
            try:
                server.service = svc
                slash_resp = asyncio.run(
                    server.handle_slash(
                        _FakeRequest(
                            {"text": "/次数"},
                            headers={
                                "X-Albedo-Channel": "qq:group:1057020972",
                                "X-Albedo-Actor-Id": "2388389247",
                                "X-Albedo-Actor": "临雀",
                            },
                        )
                    )
                )
                slash_data = json.loads(slash_resp.body.decode("utf-8"))
                self.assertTrue(slash_data["handled"])
                self.assertIn("自然恢复", slash_data["text"])
                self.assertIn("每日首言", slash_data["text"])
                self.assertIn("月白互动", slash_data["text"])
            finally:
                server.service = orig_service

    def test_v2_organic_15d_ttl_max3_cap_curated_exempt_and_three_layer_queries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_db = root / "state.db"
            _seed_state_db(state_db, "1057020972")
            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=root / "home",
                state_db=state_db,
                people_dir=root / "people",
                portraits_dir=root / "portraits",
            )
            t0 = datetime(2026, 12, 1, 4, 0, 0, tzinfo=timezone.utc)
            core = svc.store.ensure_core_deck("1057020972", t0.isoformat())

            # 1) Create 4 organic decks (15d TTL each) + 2 master curated decks (no TTL, exempt from cap!)
            for i in range(1, 5):
                t_i = t0 + timedelta(days=i)
                svc.store.create_deck(
                    group_id="1057020972",
                    slug=f"org-{i}",
                    name=f"自动卡组{i}",
                    kind="themed",
                    source="organic",
                    style="polaroid_zine",
                    status=DECK_STATUS_OPEN,
                    now=t_i.isoformat(),
                    expires_at=(t_i + timedelta(days=15)).isoformat(),
                )
            for j in range(1, 3):
                svc.store.create_deck(
                    group_id="1057020972",
                    slug=f"curated-{j}",
                    name=f"手动专题{j}",
                    kind="themed",
                    source="curated",
                    style="festive_seal",
                    status=DECK_STATUS_OPEN,
                    now=(t0 + timedelta(days=2)).isoformat(),
                )
            # Enforce at day 5: org-1 rotated out (sealed), org-2/3/4 remain open (<=3), curated-1/2 untouched!
            lc1 = curator.enforce_organic_deck_lifecycle(svc, "1057020972", now=t0 + timedelta(days=5))
            self.assertEqual(lc1["rotated"], ["org-1"])
            self.assertFalse(svc.store.deck_by_slug("1057020972", "org-1").drawable)
            open_slugs = {d.slug for d in svc.store.decks("1057020972", only_open=True)}
            self.assertEqual(open_slugs, {"core", "org-2", "org-3", "org-4", "curated-1", "curated-2"})

            # Enforce at day 20 (>15 days after org-4): ALL organic decks expired & sealed; core + curated remain open!
            lc2 = curator.enforce_organic_deck_lifecycle(svc, "1057020972", now=t0 + timedelta(days=20))
            self.assertEqual(set(lc2["expired"]), {"org-2", "org-3", "org-4"})
            open_after = {d.slug for d in svc.store.decks("1057020972", only_open=True)}
            self.assertEqual(open_after, {"core", "curated-1", "curated-2"})

            # 2) Layer 1: /卡组 default shows only open decks + hidden sealed count; /卡组 全部 shows all
            dl_open = asyncio.run(
                svc.handle_action(
                    {"action": "deck_list", "scope": "open"},
                    channel="qq:group:1057020972", actor_id="2388389247", actor_name="临雀", is_master=True,
                )
            )["content"][0]["text"]
            self.assertIn("当前开放卡池与概率", dl_open)
            self.assertIn("手动专题1", dl_open)
            self.assertNotIn("自动卡组1", dl_open)
            self.assertIn("另有 4 套已封箱", dl_open)

            dl_all = asyncio.run(
                svc.handle_action(
                    {"action": "deck_list", "scope": "all"},
                    channel="qq:group:1057020972", actor_id="2388389247", actor_name="临雀", is_master=True,
                )
            )["content"][0]["text"]
            self.assertIn("本群全部卡组", dl_all)
            self.assertIn("自动卡组1", dl_all)

            # 3) Layer 2: 20 cards in core -> 16/page pagination, /图鉴 缺, /图鉴 可升星, cross-deck /图鉴 临雀
            cur1 = svc.store.deck_by_slug("1057020972", "curated-1")
            c_linque_core = svc.store.add_card(
                group_id="1057020972", subject_id="qq_2388389247", subject_name="临雀", subject_uid="2388389247",
                rarity="R", title="常驻架构师", skill_name="推倒重来", skill_text="常驻卡技能。", note="喵",
                stats={}, now=t0.isoformat(), deck_id=core.deck_id, card_type=KIND_MEMBER,
                related_ids=["qq_2388389247"], related_names=["临雀"],
            )
            c_linque_cur = svc.store.add_card(
                group_id="1057020972", subject_id="qq_2388389247", subject_name="临雀", subject_uid="2388389247",
                rarity="SSR", title="跨年贺岁临雀", skill_name="新年发布", skill_text="主题卡技能。", note="喵",
                stats={}, now=t0.isoformat(), deck_id=cur1.deck_id, card_type=KIND_SPECIAL,
                related_ids=["qq_2388389247"], related_names=["临雀"],
            )
            for k in range(19):
                svc.store.add_card(
                    group_id="1057020972", subject_id=f"qq_{9000 + k}", subject_name=f"群友{k}", subject_uid=str(9000 + k),
                    rarity="R", title=f"测试称号{k}", skill_name="技能", skill_text="效果。", note="喵",
                    stats={}, now=t0.isoformat(), deck_id=core.deck_id, card_type=KIND_MEMBER,
                )
            # Grant 2 copies of c_linque_core (upgradable!) + 1 copy of c_linque_cur
            svc.store.grant(group_id="1057020972", owner_id="qq_2388389247", card_id=c_linque_core.card_id, now=t0.isoformat())
            svc.store.grant(group_id="1057020972", owner_id="qq_2388389247", card_id=c_linque_core.card_id, now=t0.isoformat())
            svc.store.grant(group_id="1057020972", owner_id="qq_2388389247", card_id=c_linque_cur.card_id, now=t0.isoformat())

            col_p1 = asyncio.run(
                svc.handle_action(
                    {"action": "collection", "deck": "core", "page": 1},
                    channel="qq:group:1057020972", actor_id="2388389247", actor_name="临雀", is_master=True,
                )
            )["content"][0]["text"]
            self.assertIn("第 1/2 页", col_p1)
            self.assertIn("1 张可升星", col_p1)

            col_up = asyncio.run(
                svc.handle_action(
                    {"action": "collection", "deck": "core", "filter": "upgradable"},
                    channel="qq:group:1057020972", actor_id="2388389247", actor_name="临雀", is_master=True,
                )
            )["content"][0]["text"]
            self.assertIn("~/gacha_renders/collection_", col_up)

            col_person = asyncio.run(
                svc.handle_action(
                    {"action": "collection", "deck": "临雀"},
                    channel="qq:group:1057020972", actor_id="2388389247", actor_name="临雀", is_master=True,
                )
            )["content"][0]["text"]
            self.assertIn("跨卡组全卡集", col_person)
            self.assertIn("已收集 2/2", col_person)

            # 4) Layer 3: `/卡 临雀` multi-match disambiguation vs `/卡 curated-1 1` direct card vs `card_search`
            v_multi = asyncio.run(
                svc.handle_action(
                    {"action": "view", "card": "临雀"},
                    channel="qq:group:1057020972", actor_id="2388389247", actor_name="临雀", is_master=True,
                )
            )["content"][0]["text"]
            self.assertIn("拥有多张", v_multi)
            self.assertIn("常驻架构师", v_multi)
            self.assertIn("跨年贺岁临雀", v_multi)
            self.assertNotIn("图片路径：", v_multi)

            v_deck_seq = asyncio.run(
                svc.handle_action(
                    {"action": "view", "deck": "curated-1", "card": "1"},
                    channel="qq:group:1057020972", actor_id="2388389247", actor_name="临雀", is_master=True,
                )
            )["content"][0]["text"]
            self.assertIn("跨年贺岁临雀", v_deck_seq)
            self.assertIn("图片路径：", v_deck_seq)

            cs = asyncio.run(
                svc.handle_action(
                    {"action": "card_search", "query": "SSR"},
                    channel="qq:group:1057020972", actor_id="2388389247", actor_name="临雀", is_master=True,
                )
            )["content"][0]["text"]
            self.assertIn("跨年贺岁临雀", cs)
            self.assertNotIn("常驻架构师", cs)

    def test_v2_help_poster_html_and_action(self) -> None:
        now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
        from mcp.gacha.store import Deck

        d_core = Deck(
            deck_id="dk-core", group_id="1057020972", slug="core",
            name="常驻普通群友集", subtitle="", theme="", kind="core",
            source="system", status=DECK_STATUS_OPEN, style="starlight", is_default=True,
        )
        d_org = Deck(
            deck_id="dk-org", group_id="1057020972", slug="late-night-ops",
            name="深夜排坑实录", subtitle="", theme="深夜排坑", kind="themed",
            source="organic", status=DECK_STATUS_OPEN, style="cyber_terminal",
            style_config={"bespoke": True, "style_name": "琥珀机房警报", "swatch": "linear-gradient(135deg, #100f14, #221b18, #f59e0b)"},
            expires_at=(now + timedelta(days=12)).isoformat(),
        )
        html_doc = renderer_themes.build_help_html(
            persona_name="月白",
            regen_hours=6,
            regen_max=3,
            daily_chat_max=5,
            bot_interact_max=5,
            pity_at=40,
            organic_ttl_days=15,
            max_organic_decks=3,
            active_decks=[d_core, d_org],
            now=now,
        )
        for token in (
            "一卡组一专属画风",
            "自然恢复",
            "每 6 小时自动 +1 次",
            "每日首言",
            "月白互动",
            "静默入账",
            "常驻群友集",
            "常驻 BOT 集",
            "聊斋志异",
            "不含 BOT",
            "登记立绘后解锁 SR / SSR 插画",
            "常驻 · SR 起步",
            "15 天 · 最多 3 套",
            "当前开放大池：",
            "深夜排坑实录",
            "剩12天",
            "R池",
            "不占上限",
            "S0 · 创世典藏",
            "/次数",
            "/卡组",
            "方格概率图",
            "/图鉴",
            "/卡",
            "/换卡",
            "/我的卡",
            "四阶实体卡工艺",
            "60%",
            "30%",
            "8%",
            "2%",
        ):
            self.assertIn(token, html_doc)
        self.assertNotIn("6 套卡面风格", html_doc)
        self.assertNotIn("6 套独立卡面风格", html_doc)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=root / "home",
                state_db=root / "state.db",
                persona_name="月白",
            )
            res = asyncio.run(
                svc.handle_action(
                    {"action": "help"},
                    channel="qq:group:1057020972",
                    actor_id="2388389247",
                    actor_name="临雀",
                    is_master=True,
                )
            )["content"][0]["text"]
            self.assertIn("当前开放大池", res)
            self.assertIn("静默入账", res)
            self.assertIn("每 6 小时自然恢复 1 次（上限 3）", res)
            self.assertIn("~/gacha_renders/help_", res)
            renders = list((root / "home" / "gacha_renders").glob("help_*.png"))
            self.assertEqual(len(renders), 1)
            im = Image.open(BytesIO(renders[0].read_bytes()))
            self.assertGreater(im.width, 400)
            self.assertGreater(im.height, 400)

    def test_v2_organic_decks_each_get_unique_bespoke_style(self) -> None:
        class _OrganicStubAMKR:
            configured = True

            def find_portrait(self, name: str) -> Path | None:
                return None

            async def chat(self, system: str, user: str, *, temperature: float = 0.7, timeout: float = 60.0) -> str:
                return json.dumps({
                    "title": "主题测试称号",
                    "quote": "每套自然生长卡组都有专属风格",
                    "skill_name": "专属定制",
                    "skill_text": "自动长出独一无二的卡面配色与材质。",
                    "note": "超好看喵！",
                    "tags": ["自然生长", "专属画风"],
                })

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_db = root / "state.db"
            _seed_state_db(state_db, "1057020972")
            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=root / "home",
                state_db=state_db,
                persona_name="月白",
            )
            svc.amkr = _OrganicStubAMKR()
            t0 = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
            svc.store.ensure_core_deck("1057020972", now=t0.isoformat())

            organic_specs = [
                ("深夜排坑实录", "凌晨修 Bug 代码与服务器排坑", "late-night-ops"),
                ("春日抹茶茶话", "踏青野餐、手冲抹茶与晒太阳摸鱼", "spring-matcha"),
                ("雪夜极光漫游", "冬日飘雪夜聊、极光许愿与围炉", "winter-aurora"),
            ]
            created = []
            for nm, th, sl in organic_specs:
                dk, msg = asyncio.run(
                    curator.create_and_warm_deck(
                        svc,
                        "1057020972",
                        now=t0,
                        name=nm,
                        theme=th,
                        slug=sl,
                        source="organic",
                        specs=[{"card_type": "member", "rarity": "R", "related_ids": ["qq_2388389247"], "related_names": ["临雀"], "needs_art": False}],
                        auto_open_immediately=True,
                    )
                )
                self.assertIsNotNone(dk, msg)
                assert dk is not None
                created.append(dk)

            layouts = [d.style for d in created]
            style_names = [d.style_config.get("style_name") for d in created]
            palettes = [d.style_config.get("palette_key") for d in created]
            swatches = [d.style_config.get("swatch") for d in created]

            # Every organic deck gets bespoke=True and zero collision across layouts, style names, palettes, and swatches
            self.assertTrue(all(d.style_config.get("bespoke") is True for d in created))
            self.assertEqual(len(set(layouts)), 3, f"expected 3 distinct layouts, got {layouts}")
            self.assertEqual(len(set(style_names)), 3, f"expected 3 distinct style names, got {style_names}")
            self.assertEqual(len(set(palettes)), 3, f"expected 3 distinct palettes, got {palettes}")
            self.assertEqual(len(set(swatches)), 3, f"expected 3 distinct swatches, got {swatches}")
            # First two organic decks avoid core's starlight while unused active layouts remain
            self.assertNotIn("starlight", layouts[:2])

            # Verify bespoke HTML overrides & collection theme & deck selector reflect bespoke style_name
            for dk in created:
                cards = svc.store.cards("1057020972", deck_id=dk.deck_id)
                card_html = renderer_themes.build_card_html(cards[0], deck=dk, persona_name="月白")
                self.assertIn("--deck-accent:", card_html)
                col_html = renderer_themes.build_collection_html(
                    owner_name="临雀", owned=[], pool=cards, persona_name="月白", deck=dk,
                )
                self.assertIn(dk.style_config["accent"], col_html)
            decks_html = renderer_themes.build_decks_html(
                owner_name="临雀",
                deck_rows=[{"deck": d, "got": 0, "total": 1} for d in created],
                active_deck_id=created[0].deck_id,
                persona_name="月白",
                now=t0,
            )
            for sn in style_names:
                self.assertIn(sn, decks_html)

    def test_v2_permanent_bots_trio_core_excludes_bots_and_liaozhai_sr_plus_events(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_db = root / "state.db"
            _seed_state_db(state_db, "1057020972")
            cfg_path = root / "config.yaml"
            cfg_path.write_text(
                "napcat:\n  known_bot_ids:\n    - \"3580583831\" # yuki\n    - \"999111222\" # unfamiliar passing bot\n",
                encoding="utf-8",
            )
            people_dir = root / "people"
            people_dir.mkdir(parents=True, exist_ok=True)
            (people_dir / "acquaintances.md").write_text(
                "# 群友印象\n"
                "- **yuki** (QQ 3580583831)：yuki 是池宇健开发的机器人，嘴甜爱卖萌，活人感很强。\n"
                "- **Diana** (QQ 625059815)：Diana 是 Winter 开发的机器人，较真靠谱，会核对事实。\n"
                "- **池宇健** (QQ 737337230)：他在西工大读研，自己做了群里的机器人 yuki。\n"
                "- **无妄生欢** (QQ 1419825488)：活跃分子，自己做群里的机器人卡咔。\n",
                encoding="utf-8",
            )

            # Bot detection precision: BOT notes match, human bot-developer notes MUST NOT match
            known_bots = members.load_known_bot_ids(cfg_path)
            notes = members.load_people_notes(people_dir)
            self.assertTrue(members.is_bot_member("3580583831", "Yuki", known_bot_ids=known_bots, memory_note=notes.get("qq_3580583831", "")))
            self.assertTrue(members.is_bot_member("625059815", "Diana", known_bot_ids=known_bots, memory_note=notes.get("qq_625059815", "")))
            self.assertFalse(members.is_bot_member("737337230", "池宇健", known_bot_ids=known_bots, memory_note=notes.get("qq_737337230", "")))
            self.assertFalse(members.is_bot_member("1419825488", "无妄生欢", known_bot_ids=known_bots, memory_note=notes.get("qq_1419825488", "")))

            # Seed events: familiar BOT Yuki (5 msgs), familiar BOT Diana (4 msgs), passing unfamiliar BOT (4 msgs, no note/interactions),
            # plus a lively 10-message 3-speaker small group incident burst for 聊斋志异
            now = datetime.now(timezone.utc)
            with sqlite3.connect(state_db) as _c:
                for i in range(5):
                    ts = (now - timedelta(hours=4, minutes=30 - i * 3)).isoformat().replace("+00:00", "Z")
                    _c.execute(
                        "INSERT INTO events (id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (f"ev-yuki-{i}", "qq", "qq:group:1057020972", "user", "3580583831", "Yuki", "message", f"人家来帮大家画图啦 {i}", "[]", ts),
                    )
                for i in range(4):
                    ts = (now - timedelta(hours=3, minutes=20 - i * 2)).isoformat().replace("+00:00", "Z")
                    _c.execute(
                        "INSERT INTO events (id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (f"ev-diana-{i}", "qq", "qq:group:1057020972", "user", "625059815", "Diana", "message", f"这条技术细节需要核对出处 {i}", "[]", ts),
                    )
                for i in range(4):
                    ts = (now - timedelta(hours=2, minutes=20 - i * 2)).isoformat().replace("+00:00", "Z")
                    _c.execute(
                        "INSERT INTO events (id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (f"ev-passbot-{i}", "qq", "qq:group:1057020972", "user", "999111222", "路过机器人", "message", f"路过冒泡 {i}", "[]", ts),
                    )
                burst_lines = [
                    ("2388389247", "临雀", "刚发现肥肥鱼又在科普鲸鱼不是鱼"),
                    ("737337230", "池宇健", "哈哈哈每次喊鱼都要触发十分钟海洋生物学讲座"),
                    ("2269039486", "suakitsu", "那鲸鱼算不算群里最大的哺乳动物"),
                    ("2388389247", "临雀", "算！已经开始翻维基百科截图了"),
                    ("737337230", "池宇健", "快把这段录进聊斋志异，太好笑了"),
                    ("2269039486", "suakitsu", "笑死，正名大会圆满开幕"),
                    ("2388389247", "临雀", "下次改口叫肥肥哺乳动物"),
                    ("737337230", "池宇健", "今晚全群一起补生物课"),
                    ("2269039486", "suakitsu", "学到了学到了，鲸鱼不是鱼"),
                    ("2388389247", "临雀", "全票通过鲸鱼正名提案"),
                ]
                for idx, (uid, nm, txt) in enumerate(burst_lines):
                    ts = (now - timedelta(minutes=25 - idx)).isoformat().replace("+00:00", "Z")
                    _c.execute(
                        "INSERT INTO events (id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (f"ev-lz-{idx}", "qq", "qq:group:1057020972", "user", uid, nm, "message", txt, "[]", ts),
                    )
                _c.commit()

            call_idx = {"n": 0}
            image_calls: list[tuple[str, list[Path]]] = []
            buf = BytesIO()
            Image.new("RGB", (64, 64), (80, 140, 220)).save(buf, format="PNG")
            fake_png = buf.getvalue()

            portraits_dir = root / "portraits"
            (portraits_dir / "月白").mkdir(parents=True, exist_ok=True)
            yuebai_p = portraits_dir / "月白" / "yuebai.png"
            yuebai_p.write_bytes(fake_png)
            (portraits_dir / "Yuki").mkdir(parents=True, exist_ok=True)
            yuki_p = portraits_dir / "Yuki" / "yuki.png"
            yuki_p.write_bytes(fake_png)

            class _PermAMKR:
                configured = True

                def find_portrait(self, name: str):
                    low = (name or "").strip().lower()
                    if "月白" in low:
                        return yuebai_p
                    if "yuki" in low:
                        return yuki_p
                    diana_file = portraits_dir / "Diana" / "diana.png"
                    if "diana" in low and diana_file.is_file():
                        return diana_file
                    return None

                async def generate_image(self, prompt: str, *, reference_paths=None, timeout: float = 150.0) -> bytes:
                    image_calls.append((prompt, list(reference_paths or [])))
                    return fake_png

                async def chat(self, sys_p: str, usr_p: str, timeout: float = 90.0) -> str:
                    call_idx["n"] += 1
                    if "聊斋志异" in sys_p:
                        # Intentionally return one "R" + one "SSR" to verify SR+ coercion!
                        return json.dumps({
                            "worthy": True,
                            "burst_index": 0,
                            "event_summary": "鲸鱼非鱼深夜正名大会",
                            "cards": [
                                {
                                    "card_type": "moment",
                                    "rarity": "R",
                                    "subject_name": "鲸鱼正名现场",
                                    "related_ids": ["qq_2388389247", "qq_737337230"],
                                    "related_names": ["临雀", "池宇健"],
                                    "title": "鲸鱼非鱼辩论案",
                                    "quote": "每次喊鱼都要触发海洋生物学讲座",
                                    "tags": ["生物普法", "深夜辩论"],
                                    "skill_name": "分类学反杀",
                                    "skill_text": "只要有人叫错鱼名，立刻开启十分钟硬核科普。",
                                    "note": "以后记得叫哺乳动物喵！",
                                    "scene": "青灯古卷下众人围着一只漂浮在星河中的可爱蓝鲸热议的奇幻画卷。",
                                },
                                {
                                    "card_type": "relic",
                                    "rarity": "SSR",
                                    "subject_name": "生物课本残页",
                                    "related_ids": ["qq_2269039486"],
                                    "related_names": ["suakitsu"],
                                    "title": "海洋哺乳动物证书",
                                    "quote": "全票通过鲸鱼正名提案",
                                    "tags": ["奇闻圣遗物", "全票通过"],
                                    "skill_name": "正名盖章",
                                    "skill_text": "出示此证书后，全群三回合内禁止把鲸鱼归类为鱼。",
                                    "note": "盖了章就是铁证如山喵！",
                                    "scene": "一张发出青金微光的复古火漆证书与海浪卷轴特写。",
                                },
                            ],
                        }, ensure_ascii=False)
                    return json.dumps({
                        "title": f"专属称号{call_idx['n']}",
                        "quote_line": 0,
                        "tags": ["测试梗", "活人感"],
                        "skill_name": f"招牌技{call_idx['n']}",
                        "skill_text": "在群里展现独特魅力。",
                        "note": "超可爱喵！",
                        "scene": "赛博霓虹星空下精致的角色主题收藏卡竖幅插画。",
                    }, ensure_ascii=False)

            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=root / "home",
                state_db=state_db,
                config_path=cfg_path,
                people_dir=people_dir,
                portraits_dir=portraits_dir,
                amkr=_PermAMKR(),
                webhook_url="",
            )
            svc.cards_per_day = 30

            # 0) Persona-subject detection must NOT false-positive on human devs like `临雀 （月白开发）`
            from mcp.gacha.store import Card as _Card
            c_dev = _Card(
                card_id="dev1", group_id="1057020972", no=1, subject_id="qq_2388389247",
                subject_name="临雀 （月白开发）", subject_uid="2388389247", rarity="R",
                title="开发", skill_name="写码", skill_text="写。", note="喵", stats={}, minted_at=now.isoformat(),
                related_names=("临雀 （月白开发）",),
            )
            c_yb = _Card(
                card_id="yb1", group_id="1057020972", no=2, subject_id="bot_yuebai",
                subject_name="月白", subject_uid="", rarity="SSR",
                title="司礼", skill_name="画卡", skill_text="画。", note="喵", stats={}, minted_at=now.isoformat(),
            )
            self.assertFalse(curator.card_features_persona(c_dev, "月白"))
            self.assertTrue(curator.card_features_persona(c_yb, "月白"))

            # 1) Core deck strictly excludes BOTs (and dormants any pre-existing BOT card in core)
            core = svc.store.ensure_core_deck("1057020972", now.isoformat())
            stray_bot = svc.store.add_card(
                group_id="1057020972", subject_id="qq_3580583831", subject_name="Yuki", subject_uid="3580583831",
                rarity="R", title="旧版误入BOT", skill_name="旧技能", skill_text="旧。", note="旧",
                stats={}, now=now.isoformat(), kind=KIND_MEMBER, deck_id=core.deck_id,
            )
            res_core = asyncio.run(
                curator.sync_core_pool(svc, "1057020972", now=now, mint_limit=10, min_messages=5, min_lines=4)
            )
            self.assertGreaterEqual(res_core["minted"], 3)
            self.assertTrue(svc.store.card("1057020972", stray_bot.card_id).dormant)
            drawable_core_ids = {c.subject_id for c in svc.store.drawable_cards("1057020972", deck_id=core.deck_id)}
            self.assertNotIn("qq_3580583831", drawable_core_ids)
            self.assertNotIn("qq_625059815", drawable_core_ids)
            self.assertNotIn("qq_999111222", drawable_core_ids)
            self.assertIn("qq_2388389247", drawable_core_ids)

            # 2) Permanent `bots` deck: Yuki (has portrait) gets R+SR+SSR; Diana (no portrait yet) gets ONLY R!
            res_bots = asyncio.run(curator.sync_bots_pool(svc, "1057020972", now=now, mint_limit=10))
            self.assertEqual(res_bots["familiar_bots"], 2)
            self.assertEqual(res_bots["minted"], 4)       # Yuki (R/SR/SSR=3) + Diana (R only=1)
            self.assertEqual(res_bots["art_queued"], 2)   # Only Yuki's SR + SSR art jobs
            bots_deck = svc.store.deck_by_slug("1057020972", "bots")
            self.assertIsNotNone(bots_deck)
            bot_cards = svc.store.cards("1057020972", deck_id=bots_deck.deck_id)
            by_sub: dict[str, set[str]] = {}
            for c in bot_cards:
                by_sub.setdefault(c.subject_id, set()).add(c.rarity)
            self.assertEqual(by_sub.get("qq_3580583831"), {"R", "SR", "SSR"})
            self.assertEqual(by_sub.get("qq_625059815"), {"R"})
            self.assertNotIn("qq_999111222", by_sub)
            # Re-running sync_bots_pool before Diana gets a portrait mints 0
            res_bots2 = asyncio.run(curator.sync_bots_pool(svc, "1057020972", now=now, mint_limit=10))
            self.assertEqual(res_bots2["minted"], 0)

            # 3) Permanent `liaozhai` deck chronicles 1-2 SR+ mini-event cards (coercing accidental R -> SR!)
            res_lz = asyncio.run(curator.sync_liaozhai_pool(svc, "1057020972", now=now))
            self.assertEqual(res_lz["minted"], 2)
            self.assertEqual(res_lz["art_queued"], 2)
            lz_deck = svc.store.deck_by_slug("1057020972", "liaozhai")
            self.assertIsNotNone(lz_deck)
            lz_cards = svc.store.cards("1057020972", deck_id=lz_deck.deck_id)
            self.assertEqual(len(lz_cards), 2)
            self.assertEqual(sorted(c.rarity for c in lz_cards), ["SR", "SSR"])
            self.assertTrue(all(c.rarity in ("SR", "SSR", "UR") for c in lz_cards))
            # Cooldown prevents immediate re-mint
            res_lz_cd = asyncio.run(curator.sync_liaozhai_pool(svc, "1057020972", now=now + timedelta(hours=2)))
            self.assertEqual(res_lz_cd["minted"], 0)
            self.assertEqual(res_lz_cd["reason"], "cooldown")

            # Seed cached QQ avatars (>200 bytes JPEG) so portrait-vs-avatar fallback is 100% deterministic offline
            avatars_dir = root / "gacha" / "avatars"
            avatars_dir.mkdir(parents=True, exist_ok=True)
            av_buf = BytesIO()
            Image.new("RGB", (128, 128), (110, 165, 220)).save(av_buf, format="JPEG", quality=92)
            fake_av_jpg = av_buf.getvalue()
            yuki_av = avatars_dir / "3580583831.jpg"
            linque_av = avatars_dir / "2388389247.jpg"
            chiyujian_av = avatars_dir / "737337230.jpg"
            for av_f in (yuki_av, linque_av, chiyujian_av):
                av_f.write_bytes(fake_av_jpg)

            (portraits_dir / "临雀").mkdir(parents=True, exist_ok=True)
            linque_p = portraits_dir / "临雀" / "linque.png"
            linque_p.write_bytes(fake_png)

            # Update portrait resolver to also expose 临雀 portrait for liaozhai moment test
            _orig_find = svc.amkr.find_portrait

            def _find_with_linque(name: str):
                if "临雀" in (name or ""):
                    return linque_p
                return _orig_find(name)

            svc.amkr.find_portrait = _find_with_linque

            # 4) Paint all 4 queued deck_art jobs (2 Yuki BOT cards + 2 liaozhai cards) and verify ALL 3 art rules!
            for _ in range(4):
                asyncio.run(svc.art_beat())
            self.assertEqual(len(image_calls), 4)
            bots_art_style = bots_deck.style_config["art_style"]
            lz_art_style = lz_deck.style_config["art_style"]
            for prm, refs in image_calls[:2]:
                # Rule 1 + 2 + 3 on Yuki SR/SSR: unified bots art_style, portrait wins over avatar, NEVER 月白!
                self.assertEqual(refs, [yuki_p])
                self.assertIn(bots_art_style, prm)
                self.assertNotIn("月白", prm)
                self.assertIn("Yuki", prm)
            # Liaozhai moment (临雀 has portrait, 池宇健 has avatar only): portrait first + avatar fallback + unified liaozhai style!
            lz_mom_prm, lz_mom_refs = image_calls[2]
            self.assertEqual(lz_mom_refs, [linque_p, chiyujian_av])
            self.assertIn(lz_art_style, lz_mom_prm)
            self.assertIn("人物立绘参考图", lz_mom_prm)
            self.assertIn("头像视觉元素", lz_mom_prm)
            self.assertNotIn("月白", lz_mom_prm)
            # Liaozhai relic: pure object close-up, ZERO character refs, unified liaozhai art_style!
            lz_rel_prm, lz_rel_refs = image_calls[3]
            self.assertEqual(lz_rel_refs, [])
            self.assertIn(lz_art_style, lz_rel_prm)
            self.assertNotIn("月白", lz_rel_prm)

            # 4b) Awakening a card from a themed deck inherits its deck's unified art_style & uses avatar fallback (and obeys likeness_denied!)
            matcha_deck = svc.store.create_deck(
                group_id="1057020972", slug="spring-matcha", name="春日抹茶茶话",
                kind="themed", source="organic", style="polaroid_zine",
                style_config={
                    "bespoke": True,
                    "style_name": "抹茶和纸春信",
                    "art_style": "清新日系水彩植物手绘插画，抹茶青绿与和煦日光",
                },
                status=DECK_STATUS_OPEN,
                expires_at=(now + timedelta(days=15)).isoformat(),
                now=now.isoformat(),
            )
            c_cyj = svc.store.add_card(
                group_id="1057020972", subject_id="qq_737337230", subject_name="池宇健", subject_uid="737337230",
                rarity="R", title="抹茶排坑人", skill_name="手冲算法", skill_text="一边喝抹茶一边修代码。", note="喵",
                stats={}, now=now.isoformat(), kind=KIND_MEMBER, deck_id=matcha_deck.deck_id,
                card_type=KIND_MEMBER, related_ids=["qq_737337230"], related_names=["池宇健"],
            )
            svc.store.add_art_job(
                group_id="1057020972", kind=KIND_AWAKENED, card_id=c_cyj.card_id,
                owner_id="qq_2388389247", owner_name="临雀", now=now.isoformat(),
            )
            asyncio.run(svc.art_beat())
            self.assertEqual(len(image_calls), 5)
            aw_prm, aw_refs = image_calls[4]
            self.assertEqual(aw_refs, [chiyujian_av])
            self.assertIn("清新日系水彩植物手绘插画", aw_prm)
            self.assertIn("头像视觉元素", aw_prm)
            self.assertNotIn("月白", aw_prm)
            aw_card = svc.store.awakened_from("1057020972", "qq_2388389247", c_cyj.card_id)
            self.assertIsNotNone(aw_card)
            self.assertEqual(aw_card.deck_id, matcha_deck.deck_id)

            # Respects `/我的卡 不画我` (`likeness_denied`): even when avatar exists, refs stay empty!
            svc.store.set_likeness_denied("1057020972", "qq_737337230", True)
            plan_denied = asyncio.run(curator.resolve_card_art_refs(svc, "1057020972", c_cyj))
            self.assertEqual(plan_denied["refs"], [])
            self.assertEqual(plan_denied["portrait_names"], [])
            self.assertEqual(plan_denied["avatar_names"], [])

            # 5) Once Diana's portrait is registered, next sync_bots_pool automatically unlocks her SR & SSR!
            (portraits_dir / "Diana").mkdir(parents=True, exist_ok=True)
            (portraits_dir / "Diana" / "diana.png").write_bytes(fake_png)
            res_bots3 = asyncio.run(curator.sync_bots_pool(svc, "1057020972", now=now, mint_limit=10))
            self.assertEqual(res_bots3["minted"], 2)
            self.assertEqual(res_bots3["art_queued"], 2)
            diana_rars = {c.rarity for c in svc.store.cards("1057020972", deck_id=bots_deck.deck_id) if c.subject_id == "qq_625059815"}
            self.assertEqual(diana_rars, {"R", "SR", "SSR"})

            # 6) Chinese deck aliases & organic max-3 lifecycle exemption
            self.assertEqual(svc.store.find_deck("1057020972", "bot").slug, "bots")
            self.assertEqual(svc.store.find_deck("1057020972", "聊斋").slug, "liaozhai")
            for idx in range(1, 4):
                svc.store.create_deck(
                    group_id="1057020972", slug=f"org-{idx}", name=f"自然卡组{idx}",
                    kind="themed", source="organic", style="polaroid_zine",
                    status=DECK_STATUS_OPEN, expires_at=(now + timedelta(days=15)).isoformat(),
                    now=(now + timedelta(minutes=idx)).isoformat(),
                )
            curator.enforce_organic_deck_lifecycle(svc, "1057020972", now=now + timedelta(days=20))
            open_slugs = {d.slug for d in svc.store.decks("1057020972", only_open=True)}
            # All 3 organic decks expired after 20d, while ALL 3 permanent decks remain permanently open!
            self.assertEqual(open_slugs, {"core", "bots", "liaozhai"})

    def test_v2_unified_pool_two_stage_odds_custom_deck_rates_pity_and_treemap(self) -> None:
        from mcp.gacha import rules
        from mcp.gacha.renderer import build_pool_html, squarify

        # 1) Base rarity odds are 60 / 30 / 8 / 2
        self.assertEqual(rules.RATES, {"R": 0.60, "SR": 0.30, "SSR": 0.08, "UR": 0.02})

        # 2) Squarify treemap mathematical invariants: exact total area, positive non-overlapping rects
        rects = squarify([30.0, 30.0, 25.0, 20.0, 15.0], 0.0, 0.0, 812.0, 560.0)
        self.assertEqual(len(rects), 5)
        total_area = sum(r.w * r.h for r in rects)
        self.assertAlmostEqual(total_area, 812.0 * 560.0, places=2)
        for r in rects:
            self.assertGreater(r.w, 10.0)
            self.assertGreater(r.h, 10.0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
            now_iso = now.isoformat()
            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=root / "home",
                state_db=root / "state.db",
                persona_name="月白",
            )
            svc.rng = random.Random(20261226)

            core = svc.store.ensure_core_deck("1057020972", now=now_iso)
            lz = svc.store.ensure_liaozhai_deck("1057020972", now=now_iso)
            d_matcha = svc.store.create_deck(
                group_id="1057020972",
                slug="matcha-tea",
                name="春日抹茶茶话",
                subtitle="轻盈下午茶手账",
                theme="抹茶手账",
                kind="themed",
                source="organic",
                style="starlight",
                style_config={
                    "style_name": "青瓷抹茶手账",
                    "bg_primary": "#f3efe4",
                    "bg_secondary": "#e4e8d7",
                    "accent": "#3f7a53",
                    "emblem": "❀",
                },
                caps={"draw_weight": 25.0, "ttl_days": 15},
                status=DECK_STATUS_OPEN,
                expires_at=(now + timedelta(days=12)).isoformat(),
                now=now_iso,
            )
            d_ny = svc.store.create_deck(
                group_id="1057020972",
                slug="2027-newyear",
                name="2027 元旦贺岁集",
                subtitle="新春限定",
                theme="元旦跨年",
                kind="themed",
                source="curated",
                style="starlight",
                style_config={
                    "style_name": "朱红描金御守",
                    "bg_primary": "#4a0c16",
                    "bg_secondary": "#731322",
                    "accent": "#f5cf73",
                    "emblem": "❖",
                },
                caps={
                    "draw_weight": 30.0,
                    "rarity_rates": {"R": 45, "SR": 35, "SSR": 15, "UR": 5},
                },
                status=DECK_STATUS_OPEN,
                now=now_iso,
            )
            d_empty = svc.store.create_deck(
                group_id="1057020972",
                slug="empty-open",
                name="待铸卡池",
                kind="themed",
                source="curated",
                style="starlight",
                caps={"draw_weight": 20.0},
                status=DECK_STATUS_OPEN,
                now=now_iso,
            )
            d_sealed = svc.store.create_deck(
                group_id="1057020972",
                slug="old-sealed",
                name="往期封箱池",
                kind="themed",
                source="organic",
                style="starlight",
                caps={"draw_weight": 50.0},
                status=DECK_STATUS_SEALED,
                now=now_iso,
            )

            # Seed cards: core (R only), lz (SR/SSR/UR), matcha (R/SR/SSR/UR), ny (R/SR/SSR/UR), sealed (UR)
            def add_c(dk, rar, idx):
                return svc.store.add_card(
                    group_id="1057020972",
                    subject_id=f"qq_{idx}",
                    subject_name=f"成员{idx}",
                    subject_uid=str(idx),
                    rarity=rar,
                    title=f"{dk.slug}-{rar}-{idx}",
                    skill_name="技能",
                    skill_text="效果。",
                    note="喵",
                    stats={},
                    now=now_iso,
                    deck_id=dk.deck_id,
                    card_type=KIND_MEMBER,
                )

            for i in range(1, 4):
                add_c(core, "R", 100 + i)
            add_c(lz, "SR", 201)
            add_c(lz, "SSR", 202)
            add_c(lz, "UR", 203)
            for idx, r in enumerate(("R", "SR", "SSR", "UR"), 301):
                add_c(d_matcha, r, idx)
            for idx, r in enumerate(("R", "SR", "SSR", "UR"), 401):
                add_c(d_ny, r, idx)
            add_c(d_sealed, "UR", 501)

            # 3) Exact two-stage odds: total active weight = 30 + 15 + 25 + 30 = 100
            open_decks = [d for d in svc.store.decks("1057020972", include_warming=False) if d.drawable]
            pool_inputs = svc._open_pool_inputs("1057020972", "qq_9001", open_decks)
            odds = rules.compute_pool_odds(pool_inputs)
            self.assertEqual([d.slug for d in odds.empty_decks], ["empty-open"])
            by_slug = {e.deck.slug: e for e in odds.entries}
            self.assertEqual(set(by_slug.keys()), {"core", "liaozhai", "matcha-tea", "2027-newyear"})
            self.assertAlmostEqual(by_slug["core"].deck_prob, 0.30, places=5)
            self.assertAlmostEqual(by_slug["liaozhai"].deck_prob, 0.15, places=5)
            self.assertAlmostEqual(by_slug["matcha-tea"].deck_prob, 0.25, places=5)
            self.assertAlmostEqual(by_slug["2027-newyear"].deck_prob, 0.30, places=5)

            # In-deck normalization checks
            self.assertAlmostEqual(by_slug["core"].in_deck_rates["R"], 1.0, places=5)
            self.assertAlmostEqual(by_slug["liaozhai"].in_deck_rates["R"], 0.0, places=5)
            self.assertAlmostEqual(by_slug["liaozhai"].in_deck_rates["SR"], 0.75, places=5)
            self.assertAlmostEqual(by_slug["liaozhai"].in_deck_rates["SSR"], 0.20, places=5)
            self.assertAlmostEqual(by_slug["liaozhai"].in_deck_rates["UR"], 0.05, places=5)
            self.assertFalse(by_slug["matcha-tea"].custom_rarity_rates)
            self.assertAlmostEqual(by_slug["matcha-tea"].in_deck_rates["R"], 0.60, places=5)
            self.assertTrue(by_slug["2027-newyear"].custom_rarity_rates)
            self.assertAlmostEqual(by_slug["2027-newyear"].in_deck_rates["R"], 0.45, places=5)
            self.assertAlmostEqual(by_slug["2027-newyear"].in_deck_rates["SSR"], 0.15, places=5)
            self.assertAlmostEqual(by_slug["2027-newyear"].in_deck_rates["UR"], 0.05, places=5)
            self.assertAlmostEqual(sum(odds.effective_rarity_totals.values()), 1.0, places=6)

            # 4) Unified draw_from_pool hits all 4 open decks (never sealed/empty) + pity strictly hits SSR/UR
            seen_decks: set[str] = set()
            rng = random.Random(42)
            for _ in range(300):
                res = rules.draw_from_pool(pool_inputs, rng, pity=0)
                self.assertIsNotNone(res)
                self.assertNotIn(res.deck.slug, {"old-sealed", "empty-open"})
                seen_decks.add(res.deck.slug)
            self.assertEqual(seen_decks, {"core", "liaozhai", "matcha-tea", "2027-newyear"})

            for _ in range(50):
                pity_res = rules.draw_from_pool(pool_inputs, rng, pity=rules.PITY_AT - 1)
                self.assertIsNotNone(pity_res)
                self.assertIn(pity_res.card.rarity, {"SSR", "UR"})
                self.assertEqual(pity_res.pity_after, 0)
                self.assertNotEqual(pity_res.deck.slug, "core")

            # 5) Nested-squares HTML renders per-deck theme surfaces cleanly in <style> + light mode auto-detect
            treemap_html = build_pool_html(
                owner_name="临雀",
                pool_odds=odds,
                owned_counts_by_deck={core.deck_id: (1, 3), d_ny.deck_id: (2, 4)},
                persona_name="月白",
                hidden_closed_count=1,
                now=now,
            )
            self.assertIn(".deck-box.dk-i-0", treemap_html)
            self.assertIn("dk-light", treemap_html)  # matcha light cream auto-detected!
            self.assertIn("#4a0c16", treemap_html)  # newyear crimson surface in CSS
            self.assertIn("定制出率", treemap_html)
            self.assertIn("全池综合出率", treemap_html)
            self.assertIn("待铸卡池", treemap_html)
            self.assertIn("另有 <b>1</b> 套已封箱", treemap_html)
            # Guard against HTML double-quote collision inside style="..."
            self.assertNotIn('style="left:', treemap_html.split("url(")[0][-15:])

            # 6) `/卡组` MCP action returns full odds summary & `deck_rates` updates weights/rarity_rates
            dl_txt = asyncio.run(
                svc.handle_action(
                    {"action": "deck_list"},
                    channel="qq:group:1057020972",
                    actor_id="2388389247",
                    actor_name="临雀",
                    is_master=True,
                )
            )["content"][0]["text"]
            self.assertIn("当前开放卡池与概率", dl_txt)
            self.assertIn("抽中 30.0%", dl_txt)
            self.assertIn("定制出率", dl_txt)
            self.assertIn("全池综合出率", dl_txt)

            # Non-master rejected by deck_rates
            denied_rates = asyncio.run(
                svc.handle_action(
                    {"action": "deck_rates", "deck": "2027-newyear", "draw_weight": 60},
                    channel="qq:group:1057020972",
                    actor_id="9999",
                    actor_name="路人",
                    is_master=False,
                )
            )["content"][0]["text"]
            self.assertIn("仅限临雀或月白", denied_rates)

            # Master updates weight + custom rarity_rates, then resets rarity_rates to default
            upd = asyncio.run(
                svc.handle_action(
                    {
                        "action": "deck_rates",
                        "deck": "matcha-tea",
                        "draw_weight": 50,
                        "rarity_rates": {"R": 50, "SR": 35, "SSR": 12, "UR": 3},
                    },
                    channel="qq:group:1057020972",
                    actor_id="2388389247",
                    actor_name="临雀",
                    is_master=True,
                )
            )["content"][0]["text"]
            self.assertIn("卡组基础权重=50.0", upd)
            m_reloaded = svc.store.deck_by_slug("1057020972", "matcha-tea")
            self.assertEqual(m_reloaded.caps["draw_weight"], 50.0)
            self.assertAlmostEqual(m_reloaded.caps["rarity_rates"]["SSR"], 12.0, places=2)

            reset_r = asyncio.run(
                svc.handle_action(
                    {"action": "deck_rates", "deck": "matcha-tea", "rarity_rates": {}},
                    channel="qq:group:1057020972",
                    actor_id="2388389247",
                    actor_name="临雀",
                    is_master=True,
                )
            )["content"][0]["text"]
            self.assertIn("恢复默认(60/30/8/2)", reset_r)
            _, is_custom_after = rules.deck_rarity_rates(svc.store.deck_by_slug("1057020972", "matcha-tea"))
            self.assertFalse(is_custom_after)

            # End-to-end unified `/抽卡` draw works and reports `来自卡组：`
            draw_res = asyncio.run(
                svc.handle_action(
                    {"action": "draw"},
                    channel="qq:group:1057020972",
                    actor_id="2388389247",
                    actor_name="临雀",
                    is_master=True,
                )
            )["content"][0]["text"]
            self.assertIn("【抽卡成功】", draw_res)
            self.assertIn("来自卡组：《", draw_res)

    def test_v2_yuebai_card_update_editorial_permissions_s0_guard_and_whispers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now_iso = datetime(2026, 12, 27, 3, 10, tzinfo=timezone.utc).isoformat()
            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=root / "home",
                state_db=root / "state.db",
                persona_name="月白",
            )
            av_dir = root / "gacha" / "avatars"
            av_dir.mkdir(parents=True, exist_ok=True)
            buf = BytesIO()
            Image.new("RGB", (96, 96), (70, 120, 180)).save(buf, format="JPEG")
            (av_dir / "2940667688.jpg").write_bytes(buf.getvalue())

            s0 = svc.store.create_deck(
                group_id="1057020972",
                slug="s0",
                name="S0 · 创世典藏",
                kind="legacy",
                source="system",
                style="legacy_classic",
                status=DECK_STATUS_ARCHIVED,
                now=now_iso,
            )
            core = svc.store.ensure_core_deck("1057020972", now=now_iso)

            c_s0 = svc.store.add_card(
                group_id="1057020972",
                subject_id="qq_2940667688",
                subject_name="前前前世",
                subject_uid="2940667688",
                rarity="R",
                title="注释和语义反着写的判官",
                skill_name="求求了，写一下嘛",
                skill_text="连喊三声求求了。",
                note="旧版批注",
                stats={},
                now=now_iso,
                deck_id=s0.deck_id,
                card_type=KIND_MEMBER,
            )
            c_core = svc.store.add_card(
                group_id="1057020972",
                subject_id="qq_2940667688",
                subject_name="前前前世",
                subject_uid="2940667688",
                rarity="R",
                title="人在上海，心在成都",
                skill_name="异地订阅",
                skill_text="即使不在成都，也能同步接收当地预警。抵达后连续四天见面。",
                note="外套可以隔天轮换，想见的人可得天天见喵。",
                quote="我在上海，我只是订阅了成都的地震预警",
                tags=["跨城预警", "四天两件", "天天见面"],
                stats={},
                now=now_iso,
                deck_id=core.deck_id,
                card_type=KIND_MEMBER,
            )
            svc.store.grant(group_id="1057020972", owner_id="qq_2364852749", card_id=c_core.card_id, now=now_iso)
            svc.store.grant(group_id="1057020972", owner_id="qq_2364852749", card_id=c_core.card_id, now=now_iso)
            svc.store.star_up(group_id="1057020972", owner_id="qq_2364852749", card_id=c_core.card_id, note="天天见面也要看预警喵")
            svc.store.grant(group_id="1057020972", owner_id="qq_2364852749", card_id=c_core.card_id, now=now_iso)
            svc.store.star_up(group_id="1057020972", owner_id="qq_2364852749", card_id=c_core.card_id, note="赛博地震哨兵报道喵")

            # 1) Direct /slash calls can NEVER invoke card_update
            slash_block = asyncio.run(
                svc.handle_action(
                    {"action": "card_update", "card": str(c_core.no), "title": "偷改"},
                    channel="qq:group:1057020972",
                    actor_id="2940667688",
                    actor_name="前前前世",
                    is_master=False,
                    from_slash=True,
                )
            )["content"][0]["text"]
            self.assertIn("仅限月白或临雀通过工具操作", slash_block)

            # 1b) Empty note="" is rejected so "—— 月白：" never goes blank on the card
            blank_note_err = asyncio.run(
                svc.handle_action(
                    {"action": "card_update", "card": str(c_core.no), "note": ""},
                    channel="qq:group:1057020972",
                    actor_id="2940667688",
                    actor_name="前前前世",
                    is_master=False,
                    from_slash=False,
                )
            )["content"][0]["text"]
            self.assertIn("不能清空成空白", blank_note_err)
            self.assertEqual(svc.store.card("1057020972", c_core.card_id).note, "外套可以隔天轮换，想见的人可得天天见喵。")
            # Defense-in-depth: renderer omits dangling "—— 月白：" when note is empty
            self.assertEqual(renderer_themes._whispers_html("月白", "", None), "")

            # 2) 月白 via MCP on a non-master group member turn CAN edit active V2 card copy!
            # Passing card="前前前世" automatically targets active core card (skipping archived S0 No.001).
            res = asyncio.run(
                svc.handle_action(
                    {
                        "action": "card_update",
                        "card": "前前前世",
                        "title": "跨城预警员",
                        "skill_name": "跨城地震预警",
                        "skill_text": "坐标上海，地震预警订阅的是成都。",
                        "note": "人在上海心系震中，赛博哨兵永不离线喵。",
                        "tags": ["跨城预警", "赛博哨兵"],
                        "rarity": "UR",
                        "clear_owned_notes_keyword": "见面",
                    },
                    channel="qq:group:1057020972",
                    actor_id="2940667688",
                    actor_name="前前前世",
                    is_master=False,
                    from_slash=False,
                )
            )["content"][0]["text"]
            self.assertIn("【单卡编辑已入库】", res)
            self.assertIn("跨城预警员", res)
            self.assertIn("不改动稀有度", res)
            self.assertIn("~/gacha_renders/card_edit_", res)
            self.assertIn("send_message(images=", res)

            updated = svc.store.card("1057020972", c_core.card_id)
            assert updated is not None
            self.assertEqual(updated.title, "跨城预警员")
            self.assertEqual(updated.skill_name, "跨城地震预警")
            self.assertEqual(updated.skill_text, "坐标上海，地震预警订阅的是成都。")
            self.assertEqual(updated.note, "人在上海心系震中，赛博哨兵永不离线喵。")
            self.assertEqual(updated.tags, ["跨城预警", "赛博哨兵"])
            self.assertEqual(updated.rarity, "R")

            holder = svc.store.owned("1057020972", "qq_2364852749", c_core.card_id)
            assert holder is not None
            self.assertEqual(holder.stars, 3)
            self.assertEqual(holder.notes, ["赛博地震哨兵报道喵"])

            # 3) Archived S0 legacy card remains locked unless is_master=True
            s0_denied = asyncio.run(
                svc.handle_action(
                    {"action": "card_update", "card": f"No.{c_s0.no}", "title": "改动老卡"},
                    channel="qq:group:1057020972",
                    actor_id="2940667688",
                    actor_name="前前前世",
                    is_master=False,
                    from_slash=False,
                )
            )["content"][0]["text"]
            self.assertIn("绝版典藏老卡", s0_denied)
            self.assertEqual(svc.store.card("1057020972", c_s0.card_id).title, "注释和语义反着写的判官")

            # Master CAN edit S0 card if explicitly needed
            s0_ok = asyncio.run(
                svc.handle_action(
                    {"action": "card_update", "card": str(c_s0.no), "note": "临雀修订批注"},
                    channel="qq:group:1057020972",
                    actor_id="2388389247",
                    actor_name="临雀",
                    is_master=True,
                    from_slash=False,
                )
            )["content"][0]["text"]
            self.assertIn("【单卡编辑已入库】", s0_ok)
            self.assertEqual(svc.store.card("1057020972", c_s0.card_id).note, "临雀修订批注")

            # 4) Backwards compatibility: style_override-only call still emits `单卡样式微调已入库`
            st_ok = asyncio.run(
                svc.handle_action(
                    {"action": "card_update", "card": str(c_core.no), "style_override": {"accent": "#38bdf8"}},
                    channel="qq:group:1057020972",
                    actor_id="2940667688",
                    actor_name="前前前世",
                    is_master=False,
                    from_slash=False,
                )
            )["content"][0]["text"]
            self.assertIn("单卡样式微调已入库", st_ok)
            self.assertEqual(svc.store.card("1057020972", c_core.card_id).style_override.get("accent"), "#38bdf8")

            # 5) Multiple active cards with same subject name -> disambiguation instead of silent wrong edit
            d2 = svc.store.create_deck(
                group_id="1057020972", slug="event2", name="活动池", kind="themed", source="curated",
                status=DECK_STATUS_OPEN, now=now_iso,
            )
            svc.store.add_card(
                group_id="1057020972", subject_id="qq_2940667688", subject_name="前前前世", subject_uid="2940667688",
                rarity="SR", title="活动卡前前", skill_name="技能", skill_text="效果", note="",
                stats={}, now=now_iso, deck_id=d2.deck_id, card_type=KIND_MEMBER,
            )
            ambig = asyncio.run(
                svc.handle_action(
                    {"action": "card_update", "card": "前前前世", "note": "测试"},
                    channel="qq:group:1057020972",
                    actor_id="2940667688",
                    actor_name="前前前世",
                    is_master=False,
                    from_slash=False,
                )
            )["content"][0]["text"]
            self.assertIn("匹配到多张", ambig)

    def test_v2_newyear_2027_80pct_share_13_story_cards_personal_sp_isolation_and_3star_ssp_upgrade(self) -> None:
        from mcp.gacha import newyear_2027
        from mcp.gacha.store import KIND_PERSONAL_SP

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            portraits_dir = root / "portraits"
            (portraits_dir / "临雀").mkdir(parents=True, exist_ok=True)
            fake_portrait = BytesIO()
            Image.new("RGB", (128, 192), (100, 140, 220)).save(fake_portrait, format="PNG")
            portrait_path = portraits_dir / "临雀" / "01_三视图.png"
            portrait_path.write_bytes(fake_portrait.getvalue())

            av_dir = root / "gacha" / "avatars"
            av_dir.mkdir(parents=True, exist_ok=True)
            fake_av = BytesIO()
            Image.new("RGB", (96, 96), (220, 150, 90)).save(fake_av, format="JPEG")
            (av_dir / "2388389247.jpg").write_bytes(fake_av.getvalue())
            (av_dir / "2940667688.jpg").write_bytes(fake_av.getvalue())
            av_qianqian_path = av_dir / "2940667688.jpg"

            gen_png = BytesIO()
            Image.new("RGB", (360, 240), (24, 48, 96)).save(gen_png, format="PNG")
            gen_bytes = gen_png.getvalue()

            image_calls: list[tuple[str, list[Path]]] = []
            webhooks: list[tuple[str, str]] = []

            class _NYStubAMKR:
                configured = True

                def find_portrait(self, name: str):
                    p = portraits_dir / name
                    if p.is_dir():
                        for f in p.iterdir():
                            return f
                    return None

                async def chat(self, sys_p: str, usr_p: str, timeout: float = 30.0) -> str:
                    if "2027 元旦限定个人专属" in sys_p:
                        return json.dumps({
                            "title": "2027 星历守望者",
                            "skill_name": "初晓星印",
                            "skill_text": "在 2027 零点钟声里写下新年的第一行诗。",
                            "quote": "2027 元旦快乐！",
                            "note": "这是专门写给你的 2027 元旦专属卡喵！",
                            "tags": ["2027元旦", "专属SP", "初晓星印"],
                        }, ensure_ascii=False)
                    return "升星悄悄话：离 2027 SSP 更近一步啦喵！"

                async def chat_with_images(self, *args, **kwargs) -> str:
                    return '{"pass": true, "score": 9, "issues": []}'

                async def generate_image(self, prompt: str, *, reference_paths=None, size: str = "", timeout: float = 150.0) -> bytes:
                    image_calls.append((prompt, list(reference_paths or [])))
                    return gen_bytes

            now = datetime(2026, 12, 27, 15, 0, tzinfo=timezone.utc)
            now_iso = now.isoformat()
            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=root / "home",
                state_db=root / "state.db",
                portraits_dir=portraits_dir,
                persona_name="月白",
            )
            svc.amkr = _NYStubAMKR()
            svc.rng = random.Random(20270101)

            async def _cap_hook(*, group_id: str, content: str) -> None:
                webhooks.append((group_id, content))

            svc._notify_webhook = _cap_hook  # type: ignore[method-assign]

            # Seed 3 permanent decks with drawable cards
            core, bots, lz = svc.store.ensure_permanent_decks("1057020972", now=now_iso)
            svc.store.add_card(
                group_id="1057020972", subject_id="qq_1001", subject_name="路人甲", subject_uid="1001",
                rarity="R", title="常驻甲", skill_name="技能", skill_text="效果", note="喵", stats={},
                now=now_iso, deck_id=core.deck_id, card_type=KIND_MEMBER,
            )
            svc.store.add_card(
                group_id="1057020972", subject_id="qq_1002", subject_name="机器人乙", subject_uid="1002",
                rarity="SR", title="机魂乙", skill_name="技能", skill_text="效果", note="喵", stats={},
                now=now_iso, deck_id=bots.deck_id, card_type=KIND_MEMBER,
            )
            svc.store.add_card(
                group_id="1057020972", subject_id="qq_1003", subject_name="志异丙", subject_uid="1003",
                rarity="SSR", title="奇闻丙", skill_name="技能", skill_text="效果", note="喵", stats={},
                now=now_iso, deck_id=lz.deck_id, card_type=KIND_SPECIAL,
            )

            # 1) Create 2027 New Year deck (queue_art=False for offline instant drawability)
            info = newyear_2027.ensure_ny2027_deck(svc, "1057020972", now=now, queue_art=False)
            ny_deck = info["deck"]
            self.assertEqual(ny_deck.slug, "2027-newyear")
            self.assertEqual(ny_deck.source, "curated")
            self.assertEqual(info["total_story_cards"], 13)
            rar_counts = {}
            for c in info["cards"]:
                rar_counts[c.rarity] = rar_counts.get(c.rarity, 0) + 1
            self.assertEqual(rar_counts, {"R": 5, "SR": 3, "SSR": 3, "UR": 2})

            # 2) Exact 80% pool share + base 60/30/8/2 in-deck rates
            open_decks = [d for d in svc.store.decks("1057020972", include_warming=False) if d.drawable]
            odds = rules.compute_pool_odds(svc._open_pool_inputs("1057020972", "qq_2388389247", open_decks))
            by_slug = {e.deck.slug: e for e in odds.entries}
            self.assertAlmostEqual(by_slug["2027-newyear"].deck_prob, 0.80, places=5)
            self.assertAlmostEqual(by_slug["core"].deck_prob, 0.20 * 30 / 65, places=5)
            self.assertAlmostEqual(by_slug["bots"].deck_prob, 0.20 * 20 / 65, places=5)
            self.assertAlmostEqual(by_slug["liaozhai"].deck_prob, 0.20 * 15 / 65, places=5)
            self.assertTrue(by_slug["2027-newyear"].has_personal_sp)
            self.assertAlmostEqual(by_slug["2027-newyear"].in_deck_rates["R"], 0.60, places=5)
            self.assertAlmostEqual(by_slug["2027-newyear"].in_deck_rates["SR"], 0.30, places=5)
            self.assertAlmostEqual(by_slug["2027-newyear"].in_deck_rates["SSR"], 0.08, places=5)
            self.assertAlmostEqual(by_slug["2027-newyear"].in_deck_rates["UR"], 0.02, places=5)

            # Treemap HTML renders 80% + SP badge
            t_html = renderer.build_pool_html(
                owner_name="临雀", pool_odds=odds, owned_counts_by_deck={}, persona_name="月白", now=now,
            )
            self.assertIn("80.0%", t_html)
            self.assertIn("首抽必得 SP", t_html)

            # 3) First draw hitting 2027-newyear guarantees player's own SP card; strict isolation between players
            # Give both players plenty of charges to test draws
            for uid in ("qq_2388389247", "qq_2940667688"):
                svc.store.save_player_charges(
                    "1057020972",
                    uid,
                    charges.ChargeState(regen=3, regen_anchor_at=now_iso, daily_chat=5, last_chat_day="2026-12-27", bot_interact=5, last_interact_day="2026-12-27"),
                    name="测试",
                )
            # Draw until 临雀 hits 2027-newyear (with 80% share, almost always draw #1)
            for _ in range(10):
                asyncio.run(
                    svc.handle_action(
                        {"action": "draw"},
                        channel="qq:group:1057020972", actor_id="2388389247", actor_name="临雀", is_master=True,
                    )
                )
                sp_a = svc.store.personal_sp_card("1057020972", ny_deck.deck_id, "qq_2388389247")
                if sp_a is not None:
                    break
            sp_a = svc.store.personal_sp_card("1057020972", ny_deck.deck_id, "qq_2388389247")
            self.assertIsNotNone(sp_a)
            assert sp_a is not None
            self.assertEqual(sp_a.kind, KIND_PERSONAL_SP)
            self.assertEqual(sp_a.rarity, "SP")
            self.assertEqual(sp_a.art, "")  # base SP displays avatar, no art yet
            # Verify 1st NY card owned by 临雀 WAS her own SP card
            owned_a = svc.store.owned("1057020972", "qq_2388389247", sp_a.card_id)
            self.assertIsNotNone(owned_a)

            # Player B (前前前世) also gets HIS own SP card and NEVER sees or draws Player A's SP card
            for _ in range(10):
                asyncio.run(
                    svc.handle_action(
                        {"action": "draw"},
                        channel="qq:group:1057020972", actor_id="2940667688", actor_name="前前前世", is_master=False,
                    )
                )
                sp_b = svc.store.personal_sp_card("1057020972", ny_deck.deck_id, "qq_2940667688")
                if sp_b is not None:
                    break
            sp_b = svc.store.personal_sp_card("1057020972", ny_deck.deck_id, "qq_2940667688")
            self.assertIsNotNone(sp_b)
            assert sp_b is not None
            self.assertNotEqual(sp_a.card_id, sp_b.card_id)

            # Isolation check: visible_cards & drawable_cards never expose another player's SP card
            vis_a_ids = {c.card_id for c in svc.store.visible_cards("1057020972", "qq_2388389247", deck_id=ny_deck.deck_id)}
            self.assertIn(sp_a.card_id, vis_a_ids)
            self.assertNotIn(sp_b.card_id, vis_a_ids)
            self.assertEqual(len(vis_a_ids), 14)  # 13 story + own SP
            shared_drawable_ids = {c.card_id for c in svc.store.drawable_cards("1057020972", deck_id=ny_deck.deck_id)}
            self.assertNotIn(sp_a.card_id, shared_drawable_ids)
            self.assertNotIn(sp_b.card_id, shared_drawable_ids)

            # 4) Personal SP card CANNOT be gifted or traded
            gift_res = asyncio.run(
                svc.handle_action(
                    {"action": "gift", "target": "前前前世", "card": str(sp_a.no)},
                    channel="qq:group:1057020972", actor_id="2388389247", actor_name="临雀", is_master=True,
                )
            )["content"][0]["text"]
            self.assertIn("不能赠送", gift_res)
            trade_res = asyncio.run(
                svc.handle_action(
                    {"action": "trade", "target": "前前前世", "card": str(sp_a.no), "want_card": str(sp_b.no)},
                    channel="qq:group:1057020972", actor_id="2388389247", actor_name="临雀", is_master=True,
                )
            )["content"][0]["text"]
            self.assertIn("不能拿来交换", trade_res)

            # 5) Starring SP -> 2★ (stays SP) -> 3★ auto-upgrades to SSP + queues portrait-first / avatar-second art!
            svc.store.grant(group_id="1057020972", owner_id="qq_2388389247", card_id=sp_a.card_id, now=now_iso)
            svc.store.grant(group_id="1057020972", owner_id="qq_2388389247", card_id=sp_a.card_id, now=now_iso)
            star2 = asyncio.run(
                svc.handle_action(
                    {"action": "star", "card": str(sp_a.no)},
                    channel="qq:group:1057020972", actor_id="2388389247", actor_name="临雀", is_master=True,
                )
            )["content"][0]["text"]
            self.assertIn("升到了 2★", star2)
            self.assertEqual(svc.store.card("1057020972", sp_a.card_id).rarity, "SP")

            wake_ev = asyncio.Event()
            svc._art_wake = wake_ev
            star3 = asyncio.run(
                svc.handle_action(
                    {"action": "star", "card": str(sp_a.no)},
                    channel="qq:group:1057020972", actor_id="2388389247", actor_name="临雀", is_master=True,
                )
            )["content"][0]["text"]
            self.assertIn("升级为【SSP】", star3)
            self.assertIn("立刻开画", star3)
            self.assertNotIn("图片路径：", star3)  # no premature avatar-only SSP card while painting
            self.assertTrue(wake_ev.is_set())  # wakes background art_beat immediately at t=0s
            slash_star3 = server._format_slash_reply(star3)
            self.assertEqual(slash_star3["images"], [])
            self.assertIn("升级为【SSP】", slash_star3["text"])
            self.assertEqual(svc.store.card("1057020972", sp_a.card_id).rarity, "SSP")

            # Legacy action=awaken explains that /觉醒 has been removed
            aw_msg = asyncio.run(
                svc.handle_action(
                    {"action": "awaken", "card": str(sp_a.no)},
                    channel="qq:group:1057020972", actor_id="2388389247", actor_name="临雀", is_master=True,
                )
            )["content"][0]["text"]
            self.assertIn("觉醒指令已移除", aw_msg)

            # Art beat paints 临雀's SSP using her REGISTERED PORTRAIT first!
            asyncio.run(svc.art_beat())
            self.assertEqual(len(image_calls), 1)
            prm_a, refs_a = image_calls[0]
            self.assertEqual(refs_a, [portrait_path])
            self.assertIn("2027", prm_a)
            sp_a_painted = svc.store.card("1057020972", sp_a.card_id)
            self.assertTrue(sp_a_painted.art.startswith("ssp_"))
            self.assertEqual((sp_a_painted.art_meta or {}).get("ref_mode"), "portrait")
            self.assertTrue(any("SSP" in msg and "临雀" in msg for _, msg in webhooks))

            # Now star 前前前世's SP (no portrait!) -> 3★ SSP -> art_beat falls back to his QQ AVATAR!
            svc.store.grant(group_id="1057020972", owner_id="qq_2940667688", card_id=sp_b.card_id, now=now_iso)
            svc.store.grant(group_id="1057020972", owner_id="qq_2940667688", card_id=sp_b.card_id, now=now_iso)
            asyncio.run(svc.handle_action({"action": "star", "card": str(sp_b.no)}, channel="qq:group:1057020972", actor_id="2940667688", actor_name="前前前世", is_master=False))
            asyncio.run(svc.handle_action({"action": "star", "card": str(sp_b.no)}, channel="qq:group:1057020972", actor_id="2940667688", actor_name="前前前世", is_master=False))
            asyncio.run(svc.art_beat())
            self.assertEqual(len(image_calls), 2)
            _prm_b, refs_b = image_calls[1]
            self.assertEqual(refs_b, [av_qianqian_path])
            sp_b_painted = svc.store.card("1057020972", sp_b.card_id)
            self.assertEqual(sp_b_painted.rarity, "SSP")
            self.assertEqual((sp_b_painted.art_meta or {}).get("ref_mode"), "avatar")

            # 6) Auto-seals cleanly at 2027-01-05 00:00+08:00 (2027-01-04 16:00Z)
            res_exp = curator.enforce_organic_deck_lifecycle(
                svc, "1057020972", now=datetime(2027, 1, 4, 16, 1, tzinfo=timezone.utc)
            )
            self.assertIn("2027-newyear", res_exp["expired"])
            self.assertEqual(svc.store.deck("1057020972", ny_deck.deck_id).status, DECK_STATUS_SEALED)

    def test_open_book_collection_binder_html_and_pagination(self) -> None:
        from io import BytesIO
        from PIL import Image

        buf = BytesIO()
        Image.new("RGB", (64, 64), (180, 140, 90)).save(buf, format="JPEG", quality=85)
        fake_jpg = buf.getvalue()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=root / "home",
                state_db=root / "state.db",
                persona_name="月白",
            )
            now_iso = datetime.now(timezone.utc).isoformat()
            core, bots, liaozhai = svc.store.ensure_permanent_decks("1057020972", now_iso)

            # Create 14 cards in core to verify 12-pocket spread pagination (2 pages: 12 + 2)
            cards = []
            for idx in range(1, 15):
                c = svc.store.add_card(
                    group_id="1057020972",
                    subject_id=f"qq_10000{idx}",
                    subject_name=f"群友{idx}号",
                    subject_uid=f"10000{idx}",
                    rarity="SSR" if idx == 1 else "R",
                    title=f"头衔{idx}",
                    skill_name=f"技能{idx}",
                    skill_text="测试描述",
                    note="月白寄语",
                    stats={},
                    deck_id=core.deck_id,
                    now=now_iso,
                )
                cards.append(c)

            from mcp.gacha.store import Owned

            owned_items = [
                Owned(card=cards[0], copies=2, stars=3),
                Owned(card=cards[1], copies=1, stars=1),
            ]
            # 1) Canonical liaozhai_relic keeps warm antique parchment pages (is_light_page)
            lz_html = renderer_themes.build_collection_html(
                owner_name="临雀",
                owned=owned_items[:1],
                pool=cards[:2],
                persona_name="月白",
                deck=liaozhai,
                card_thumbs={cards[0].card_id: {"art": fake_jpg}},
                binder_tabs=[("常驻", False), ("BOT", False), ("志异", True), ("S0", False)],
            )
            self.assertIn("binder-cover", lz_html)
            self.assertIn("spine-gutter", lz_html)
            self.assertIn("rg-4", lz_html)
            self.assertIn("bookmark-headband", lz_html)
            self.assertIn("bookmark-ribbon", lz_html)
            self.assertIn("edge-tab-ascii", lz_html)
            self.assertIn("#f5eee0", lz_html)  # warm antique parchment on liaozhai_relic
            self.assertIn('class="mc-art"', lz_html)
            self.assertIn("pocket-locked", lz_html)
            self.assertIn("pocket-blank", lz_html)
            self.assertIn("repeat(3, minmax(0, 1fr))", lz_html)

            # 2) Owned avatar fallback renders medallion
            av_html = renderer_themes.build_collection_html(
                owner_name="临雀",
                owned=owned_items[1:2],
                pool=cards[1:2],
                persona_name="月白",
                deck=core,
                card_thumbs={cards[1].card_id: {"avatar": fake_jpg}},
            )
            self.assertIn("mc-av-ring", av_html)

            # 3) End-to-end /图鉴 pagination with 14 cards -> 12 per spread -> 2 pages
            svc.store.grant(group_id="1057020972", owner_id="qq_2388389247", card_id=cards[0].card_id, now=now_iso)
            res = asyncio.run(
                svc.handle_action(
                    {"action": "collection", "deck": "core", "page": 1},
                    channel="qq:group:1057020972",
                    actor_id="2388389247",
                    actor_name="临雀",
                    is_master=True,
                )
            )["content"][0]["text"]
            self.assertIn("第 1/2 页", res)
            self.assertIn("~/gacha_renders/collection_", res)

    def test_v2_independent_group_bonus_draws_idempotent_and_new_player_claim(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            data_dir = root / "gacha"
            home_dir = root / "home"
            state_db = root / "state.db"
            _seed_state_db(state_db, "1057020972")
            now = datetime(2026, 12, 27, 15, 30, tzinfo=timezone.utc)
            now_iso = now.isoformat()
            svc = server.GachaService(
                data_dir=data_dir,
                home_dir=home_dir,
                state_db=state_db,
                rng=random.Random(123),
            )
            core = svc.store.ensure_core_deck("1057020972", now=now_iso)
            card = svc.store.add_card(
                group_id="1057020972",
                subject_id="qq_2388389247",
                subject_name="临雀",
                subject_uid="2388389247",
                rarity="R",
                title="测卡",
                skill_name="测技",
                skill_text="用于测试独立赠抽",
                note="好喵",
                stats={},
                now=now_iso,
                deck_id=core.deck_id,
                deck_seq=1,
            )

            # Existing player already maxed on regen(3) + daily_chat(5)
            svc.store.save_player_charges(
                "1057020972",
                "qq_2388389247",
                charges.ChargeState(
                    regen=3,
                    daily_chat=5,
                    last_chat_day="2026-12-27",
                    bot_interact=0,
                    initialized=True,
                ),
                name="临雀",
            )

            # Grant +3 independent bonus draws to everyone in the group
            g1 = svc.store.grant_group_bonus_charges(
                "1057020972",
                grant_id="ny2027_launch",
                amount=3,
                label="2027元旦开池福利",
                now=now_iso,
            )
            self.assertFalse(g1["already_granted"])
            self.assertEqual(g1["updated_players"], 1)

            # Idempotent replay must NOT double-credit
            g2 = svc.store.grant_group_bonus_charges(
                "1057020972",
                grant_id="ny2027_launch",
                amount=3,
                label="2027元旦开池福利",
                now=now_iso,
            )
            self.assertTrue(g2["already_granted"])
            self.assertEqual(g2["updated_players"], 0)

            # Existing maxed player now has 3 + 5 + 0 + 3 = 11 draws (uncapped!)
            p1 = svc._sync_player_charges("1057020972", "qq_2388389247", now=now, name="临雀")
            self.assertEqual(p1.bonus, 3)
            self.assertEqual(p1.total, 11)
            compact = charges.format_charges_compact(p1, now=now)
            self.assertIn("活动赠抽 3", compact)

            # Brand-new lurker who had NO row in players automatically claims 3 regen + 3 bonus = 6!
            p2 = svc._sync_player_charges("1057020972", "qq_999888777", now=now, name="新群友")
            self.assertEqual(p2.regen, 3)
            self.assertEqual(p2.bonus, 3)
            self.assertEqual(p2.total, 6)

            # Spending order: regen(3) -> bonus(3), so regen timer starts immediately and bonus never blocks caps
            buckets = []
            for _ in range(6):
                _, b, rem = svc.store.record_draw(
                    group_id="1057020972",
                    owner_id="qq_999888777",
                    card=card,
                    pity_after=1,
                    now=now_iso,
                    name="新群友",
                )
                buckets.append(b)
            self.assertEqual(buckets, ["regen", "regen", "regen", "bonus", "bonus", "bonus"])
            self.assertEqual(rem.total, 0)
            self.assertEqual(rem.bonus, 0)

            # Even another brand-new player going straight to record_draw without /次数 still claims +3 bonus!
            _, b_first, rem3 = svc.store.record_draw(
                group_id="1057020972",
                owner_id="qq_777666555",
                card=card,
                pity_after=1,
                now=now_iso,
                name="直抽群友",
            )
            self.assertEqual(b_first, "regen")
            self.assertEqual(rem3.regen, 2)
            self.assertEqual(rem3.bonus, 3)
            self.assertEqual(rem3.total, 5)

    def test_v2_star_2_and_3_card_fx_and_max_star_astral_shard_exchange(self) -> None:
        from .renderer import themes as renderer_themes

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state_db = root / "state.db"
            _seed_state_db(state_db, "1057020972")
            now = datetime(2027, 1, 1, 8, 0, tzinfo=timezone.utc)
            now_iso = now.isoformat()
            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=root / "home",
                state_db=state_db,
                rng=random.Random(99),
            )
            core = svc.store.ensure_core_deck("1057020972", now=now_iso)
            card = svc.store.add_card(
                group_id="1057020972",
                subject_id="qq_2388389247",
                subject_name="临雀",
                subject_uid="2388389247",
                rarity="R",
                title="星轨守护者",
                skill_name="星辉护盾",
                skill_text="星级越高卡面特效越耀眼。",
                note="加油喵！",
                stats={},
                now=now_iso,
                deck_id=core.deck_id,
                deck_seq=1,
            )

            # 1) HTML craft verification across 1★, 2★, 3★
            h1 = renderer_themes.build_card_html(card, deck=core, deck_total=1, stars=1)
            h2 = renderer_themes.build_card_html(card, deck=core, deck_total=1, stars=2)
            h3 = renderer_themes.build_card_html(card, deck=core, deck_total=1, stars=3)
            self.assertIn("card-slab rarity-R star-1", h1)
            self.assertNotIn('<div class="star-fx star-fx-2"', h1)
            self.assertNotIn('<div class="star-fx star-fx-3"', h1)
            self.assertIn("card-slab rarity-R star-2", h2)
            self.assertIn('<div class="star-fx star-fx-2"', h2)
            self.assertIn('class="stars stars-2"', h2)
            self.assertIn("card-slab rarity-R star-3", h3)
            self.assertIn('<div class="star-fx star-fx-3"', h3)
            self.assertIn('class="stars stars-3"', h3)
            self.assertIn("MAX", h3)

            # 2) Single-draw 3★ duplicate conversion: 1/3 -> 2/3 -> 3/3 auto-exchange +1 draw -> 0/3
            svc.store.save_player_charges(
                "1057020972",
                "qq_2388389247",
                charges.ChargeState(regen=3, daily_chat=0, bot_interact=0, bonus=0, initialized=True),
                name="临雀",
            )
            for _ in range(3):
                svc.store.grant(group_id="1057020972", owner_id="qq_2388389247", card_id=card.card_id, now=now_iso)
            self.assertEqual(svc.store.star_up(group_id="1057020972", owner_id="qq_2388389247", card_id=card.card_id, note="2星"), 2)
            self.assertEqual(svc.store.star_up(group_id="1057020972", owner_id="qq_2388389247", card_id=card.card_id, note="3星"), 3)
            self.assertEqual(svc.store.owned("1057020972", "qq_2388389247", card.card_id).copies, 1)

            # Draw #1 -> 1/3 shard, 2 draws left
            m1: dict[str, Any] = {}
            c1, _, rem1 = svc.store.record_draw(
                group_id="1057020972", owner_id="qq_2388389247", card=card, pity_after=1, now=now_iso, out_meta=m1,
            )
            self.assertTrue(m1["shard_converted"])
            self.assertEqual((c1, m1["draws_exchanged"], rem1.astral_shards, rem1.total), (1, 0, 1, 2))
            self.assertIn("星象碎片 1/3", charges.format_charges_compact(rem1, now=now))

            # Draw #2 -> 2/3 shards, 1 draw left
            m2: dict[str, Any] = {}
            _, _, rem2 = svc.store.record_draw(
                group_id="1057020972", owner_id="qq_2388389247", card=card, pity_after=2, now=now_iso, out_meta=m2,
            )
            self.assertEqual((m2["draws_exchanged"], rem2.astral_shards, rem2.total), (0, 2, 1))

            # Draw #3 -> 3/3 shards -> auto-exchanges +1 independent bonus draw! (1 - 1 + 1 = 1 draw left, 0/3 shards)
            m3: dict[str, Any] = {}
            c3, _, rem3 = svc.store.record_draw(
                group_id="1057020972", owner_id="qq_2388389247", card=card, pity_after=3, now=now_iso, out_meta=m3,
            )
            self.assertEqual((c3, m3["draws_exchanged"], rem3.astral_shards, rem3.bonus, rem3.total), (1, 1, 0, 1, 1))
            self.assertEqual(svc.store.owned("1057020972", "qq_2388389247", card.card_id).copies, 1)

            # 3) Full-card binder pocket HTML check (uses card_png directly inside translucent sleeve)
            owned_obj = svc.store.owned("1057020972", "qq_2388389247", card.card_id)
            fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
            binder_html = renderer_themes.build_collection_html(
                owner_name="临雀",
                owned=[owned_obj],
                pool=[card],
                persona_name="月白",
                deck=core,
                card_thumbs={card.card_id: {"card_png": fake_png}},
            )
            self.assertIn("pocket-fullcard", binder_html)
            self.assertIn('class="fc-img"', binder_html)
            self.assertNotIn('<div class="fc-status', binder_html)  # copies==1 & not actionable -> unobstructed full card!

            binder_html_up = renderer_themes.build_collection_html(
                owner_name="临雀",
                owned=[type(owned_obj)(card=card, copies=2, stars=1, notes=[])],
                pool=[card],
                persona_name="月白",
                deck=core,
                upgradable_ids={card.card_id},
                card_thumbs={card.card_id: {"card_png": fake_png}},
            )
            self.assertIn("▲ 可升星 · ×2", binder_html_up)

    def test_v2_core_r_max_star_auto_grants_shared_ssr_and_awaken_removed(self) -> None:
        """Permanent Core R card hitting 3★ auto-generates ONE shared SSR card and grants that same SSR to later players."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state_db = root / "state.db"
            _seed_state_db(state_db, "1057020972")

            # Build tiny valid 1x1 PNG for stubbed image generation
            from io import BytesIO
            from PIL import Image
            buf = BytesIO()
            Image.new("RGB", (64, 64), (30, 50, 90)).save(buf, format="PNG")
            valid_png = buf.getvalue()

            class _CoreSSRStubAMKR:
                configured = True
                chat_calls = 0
                image_calls = 0

                async def chat(self, system: str, user: str) -> str:
                    self.chat_calls += 1
                    return json.dumps(
                        {
                            "title": "月下星轨守望者",
                            "skill_name": "星穹共鸣",
                            "skill_text": "全群首位满星者铸成，后来者共享同辉。",
                            "note": "献给每一位把临雀升满三星的收藏家～",
                            "scene": "月夜星空下的梦幻书斋与温柔金辉",
                        },
                        ensure_ascii=False,
                    )

                async def generate_image(self, prompt: str, *, reference_paths=None, aspect_ratio="3:2", size="2K") -> bytes:
                    self.image_calls += 1
                    return valid_png

                async def inspect_image(self, image_bytes: bytes, prompt: str) -> str:
                    return json.dumps({"score": 9, "issues": []})

                def find_portrait(self, name: str):
                    return None

            stub = _CoreSSRStubAMKR()
            svc = server.GachaService(
                data_dir=root / "gacha",
                home_dir=root / "home",
                state_db=state_db,
                portraits_dir=root / "portraits",
                amkr=stub,
                rng=random.Random(19),
            )
            wake_ev = asyncio.Event()
            svc._art_wake = wake_ev
            webhooks: list[tuple[str, str]] = []

            async def fake_wh(group_id: str, content: str) -> None:
                webhooks.append((group_id, content))

            svc._notify_webhook = fake_wh  # type: ignore[method-assign]
            now_iso = datetime.now(timezone.utc).isoformat()
            core = svc.store.ensure_core_deck("1057020972", now=now_iso)
            r_card = svc.store.add_card(
                group_id="1057020972",
                subject_id="qq_2388389247",
                subject_name="临雀",
                subject_uid="2388389247",
                rarity="R",
                title="星轨记录者",
                skill_name="星光笔记",
                skill_text="把日常变成星辰。",
                note="加油喵！",
                stats={},
                now=now_iso,
                deck_id=core.deck_id,
                deck_seq=1,
            )

            # 0) /觉醒 command is completely removed from parser & TOOLS enum
            self.assertIsNone(server.parse_slash_command("/觉醒"))
            self.assertIsNone(server.parse_slash_command(f"/觉醒 {r_card.no}"))
            self.assertNotIn("awaken", server.TOOLS[0]["inputSchema"]["properties"]["action"]["enum"])

            # 1) Player A & Player B BOTH reach 3★ BEFORE art_beat runs -> only ONE shared art_job is queued!
            for uid in ("qq_1001", "qq_1002", "qq_1003"):
                for _ in range(3):
                    svc.store.grant(group_id="1057020972", owner_id=uid, card_id=r_card.card_id, now=now_iso)
                svc.store.star_up(group_id="1057020972", owner_id=uid, card_id=r_card.card_id, note="二星")

            res_a = asyncio.run(
                svc.handle_action(
                    {"action": "star", "card": str(r_card.no), "note": "A的三星"},
                    channel="qq:group:1057020972", actor_id="1001", actor_name="甲", is_master=False,
                )
            )["content"][0]["text"]
            self.assertIn("全群唯一的对应 SSR 典藏卡", res_a)
            self.assertTrue(wake_ev.is_set())

            # Player B hits 3★ while still painting -> does NOT enqueue a 2nd job!
            res_b = asyncio.run(
                svc.handle_action(
                    {"action": "star", "card": str(r_card.no), "note": "B的三星"},
                    channel="qq:group:1057020972", actor_id="1002", actor_name="乙", is_master=False,
                )
            )["content"][0]["text"]
            self.assertIn("正在后台绘制中", res_b)

            # 2) art_beat paints the ONE shared SSR and automatically grants it to BOTH A and B!
            asyncio.run(svc.art_beat())
            self.assertEqual(stub.image_calls, 1)
            self.assertIsNone(svc.store.next_art_job())
            shared_ssr = svc.store.ssr_for_base("1057020972", r_card.card_id)
            self.assertIsNotNone(shared_ssr)
            self.assertEqual(shared_ssr.rarity, "SSR")
            self.assertEqual(shared_ssr.kind, KIND_AWAKENED)
            self.assertIsNotNone(svc.store.owned("1057020972", "qq_1001", shared_ssr.card_id))
            self.assertIsNotNone(svc.store.owned("1057020972", "qq_1002", shared_ssr.card_id))
            self.assertIsNone(svc.store.owned("1057020972", "qq_1003", shared_ssr.card_id))
            self.assertTrue(any("共享 SSR 典藏卡" in msg for _, msg in webhooks))

            # 3) Player C later hits 3★ on the SAME Core R card -> NO new generation, IMMEDIATELY gifted the EXACT SAME SSR + 2 images!
            res_c = asyncio.run(
                svc.handle_action(
                    {"action": "star", "card": str(r_card.no), "note": "C的三星"},
                    channel="qq:group:1057020972", actor_id="1003", actor_name="丙", is_master=False,
                )
            )["content"][0]["text"]
            self.assertIn("自动获赠对应共享 SSR 典藏卡", res_c)
            self.assertIn(shared_ssr.label, res_c)
            self.assertEqual(stub.image_calls, 1)  # NEVER painted a second time!
            self.assertIsNone(svc.store.next_art_job())
            all_ssr = [c for c in svc.store.cards("1057020972") if c.kind == KIND_AWAKENED and c.base_card == r_card.card_id]
            self.assertEqual(len(all_ssr), 1)
            self.assertIsNotNone(svc.store.owned("1057020972", "qq_1003", shared_ssr.card_id))
            slash_c = server._format_slash_reply(res_c)
            self.assertEqual(len(slash_c["images"]), 2)  # both 3★ R card and gifted SSR card!


if __name__ == "__main__":
    unittest.main()
