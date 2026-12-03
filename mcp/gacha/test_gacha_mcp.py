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

from mcp.gacha import members, server
from mcp.gacha.store import KIND_AWAKENED, KIND_MEMBER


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

                # Draw renders PNG cleanly and consumes draw quota
                _, res = call(
                    {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "draw"}}},
                    alice_h,
                )
                txt = res["result"]["content"][0]["text"]
                self.assertIn("抽卡成功", txt)
                self.assertIn("~/gacha_renders/draw_", txt)
                rendered_files = list((home_dir / "gacha_renders").glob("draw_*.png"))
                self.assertEqual(len(rendered_files), 1)
                self.assertGreater(rendered_files[0].stat().st_size, 5000)

                # Second draw without refresh -> drawn out
                _, res = call(
                    {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "draw"}}},
                    alice_h,
                )
                self.assertIn("用完", res["result"]["content"][0]["text"])

                # Non-master refresh_now rejected; master refresh_now succeeds
                _, res = call(
                    {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "refresh_now"}}},
                    alice_h,
                )
                self.assertIn("仅限临雀", res["result"]["content"][0]["text"])
                _, res = call(
                    {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "refresh_now"}}},
                    master_h,
                )
                self.assertIn("立即刷新", res["result"]["content"][0]["text"])

                # Collection & mine & likeness_on
                _, res = call(
                    {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "collection"}}},
                    alice_h,
                )
                self.assertIn("1/2", res["result"]["content"][0]["text"])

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

                # Star-up with duplicate copies and custom whisper -> then max star -> awaken queued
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
                self.assertIn("觉醒任务已排入画板", res["result"]["content"][0]["text"])
                self.assertIsNotNone(svc.store.next_art_job())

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

                # Bonds auto-detection from state.db + unlocked bond & collection badges
                svc.store.grant(group_id="1057020972", owner_id="qq_2388389247", card_id=c1.card_id, now=now_iso)
                _, res = call(
                    {"jsonrpc": "2.0", "id": 17, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "bonds"}}},
                    master_h,
                )
                btxt = res["result"]["content"][0]["text"]
                self.assertIn("群友羁绊", btxt)
                self.assertIn("1/1", btxt)

                _, res = call(
                    {"jsonrpc": "2.0", "id": 18, "method": "tools/call", "params": {"name": "gacha", "arguments": {"action": "collection"}}},
                    master_h,
                )
                ctxt = res["result"]["content"][0]["text"]
                self.assertIn("满星大师", ctxt)
                self.assertIn("羁绊达人", ctxt)
                self.assertIn("已点亮 1/1", ctxt)

                # Direct /slash fast-path returns pure image for image commands and clean text for quota-exhausted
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
                self.assertTrue(sres["handled"])
                self.assertEqual(sres["text"], "")
                self.assertEqual(len(sres["images"]), 1)
                self.assertTrue(sres["images"][0].startswith("~/gacha_renders/bonds_"))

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

            # 3) Repeatedly failing art job stops at ART_MAX_ATTEMPTS instead of looping forever
            failing_stub = _StubAMKR(b"")
            svc.amkr = failing_stub
            svc.store.grant(group_id="1057020972", owner_id="qq_999", card_id=base.card_id, now=now_iso)
            svc.store.add_art_job(
                group_id="1057020972",
                kind=KIND_AWAKENED,
                card_id=base.card_id,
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


if __name__ == "__main__":
    unittest.main()
