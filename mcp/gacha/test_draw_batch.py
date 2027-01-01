"""Offline slash-to-SQLite tests. No avatar, model or browser required."""
import asyncio
import random
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from . import server
from .charges import ChargeState
from .test_gacha_mcp import _seed_state_db


class TestDrawBatch(unittest.TestCase):
    group = "12345678"
    owner = "qq_123456789"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        _seed_state_db(self.root / "state.db", self.group)
        av_patch = patch.object(server.GachaService, "_fetch_avatar_by_uid", return_value=None)
        av_patch.start()
        self.addCleanup(av_patch.stop)
        self.svc = self.service()
        self.db = self.svc.store
        self.now = server._now()
        self.deck = self.db.create_deck(group_id=self.group, slug="test", name="测试", now=self.now.isoformat())
        self.balance(12)

    def service(self):
        return server.GachaService(
            data_dir=self.root, home_dir=self.root, state_db=self.root / "state.db",
            db_dsn="", state_dsn="", rng=random.Random(7), webhook_url="",
        )

    def balance(self, amount):
        self.db.save_player_charges(self.group, self.owner, ChargeState(
            initialized=True, regen=3, daily_chat=4, bot_interact=2, bonus=amount - 9,
        ))

    def card(self, rarity="R", supply=0, deck=None):
        return self.db.add_card(
            group_id=self.group, subject_id="qq_987654321", subject_name="小月",
            subject_uid="987654321", rarity=rarity, title="月下漫步", skill_name="测试",
            skill_text="测试", stats={}, note="", supply=supply, now=self.now.isoformat(),
            deck_id=(deck or self.deck).deck_id,
        )

    def run_slash(self, count=10):
        return self.command(f"/抽卡 {count}")

    def command(self, text):
        res = asyncio.run(self.svc.handle_action(
            server.parse_slash_command(text), channel="qq:group:" + self.group,
            actor_id=self.owner, actor_name="玩家", is_master=False, from_slash=True,
        ))
        return server._format_slash_reply(res["content"][0]["text"])

    def player(self):
        return self.db.player(self.group, self.owner)

    def test_route(self):
        parse = server.parse_slash_command
        self.assertEqual(parse("/抽卡"), {"action": "draw"})
        for n in range(1, 11):
            expected = {"action": "draw"} if n == 1 else {"action": "draw", "count": n}
            for prefix in ("", "x", "X"):
                self.assertEqual(parse(f"/抽卡 {prefix}{n}"), expected)
        self.assertEqual(parse("/抽卡 概率")["action"], "deck_list")
        self.assertEqual(parse("/抽卡 次数")["action"], "charges")

    def test_sheet_and_spend(self):
        card = self.card()
        captured = {}
        orig_render = server.render_draw_batch

        def spy_render(*args, **kwargs):
            captured["card_images"] = kwargs.get("card_images")
            return orig_render(*args, **kwargs)

        with patch.object(server, "render_draw_batch", side_effect=spy_render):
            reply = self.run_slash()
        self.assertIn("新增 1 张，剩余 2 抽", reply["text"])
        self.assertEqual(len(reply["images"]), 1)
        self.assertIn(card.card_id, captured.get("card_images") or {})
        self.assertTrue(captured["card_images"][card.card_id].startswith(b"\x89PNG"))
        with Image.open(self.root / reply["images"][0][2:]) as sheet:
            self.assertEqual(sheet.size, (1928, 1324))
            sheet.load()
        player = self.player()
        self.assertEqual((player.total, player.pity, player.charges.bonus, player.charges.total), (10, 10, 2, 2))
        self.assertEqual(self.db.owned(self.group, self.owner, card.card_id).copies, 10)

    def test_nine_not_spent(self):
        self.balance(9)
        before = self.player()
        with patch.object(self.db, "record_draw") as record:
            self.assertIn("只有 9 次", self.run_slash()["text"])
            record.assert_not_called()
        self.assertEqual(self.player(), before)

    def test_limited_pool_exhaustion_rolls_back(self):
        card = self.card(supply=3)
        before = self.player()
        self.assertIn("未扣", self.run_slash()["text"])
        self.assertEqual(self.player(), before)
        self.assertEqual(self.db.card(self.group, card.card_id).issued, 0)
        self.assertIsNone(self.db.owned(self.group, self.owner, card.card_id))

    def test_fault_after_seventh_award(self):
        card = self.card()
        original = self.db.record_draw
        before = self.player()

        def fault(**kwargs):
            result = original(**kwargs)
            if result[0] == 7:
                raise RuntimeError("injected")
            return result

        with patch.object(self.db, "record_draw", side_effect=fault):
            with self.assertRaisesRegex(RuntimeError, "injected"):
                self.run_slash(8)
        self.assertEqual(self.player(), before)
        self.assertIsNone(self.db.owned(self.group, self.owner, card.card_id))
        self.assertIn("新增 1 张", self.run_slash()["text"])

    def test_pity_and_limited_refresh(self):
        self.card()
        high = self.card("SSR", 1)
        with self.db._connect() as conn:
            conn.execute("UPDATE players SET pity = ?", (server.PITY_AT - 1,))
        rows, remaining, _, _ = self.svc._settle_batch(self.group, self.owner, "玩家", self.now, 10)
        self.assertEqual(rows[0][0].card_id, high.card_id)
        self.assertEqual([n for _, n in rows], [1, *range(1, 10)])
        self.assertEqual((self.player().pity, remaining), (9, 2))

    def test_personal_sp(self):
        deck = self.db.create_deck(group_id=self.group, slug="sp", name="限定", now=self.now.isoformat(),
                                   caps={"personal_sp": True, "personal_sp_dup_rate": 1})
        self.card(deck=deck)
        rows, _, _, _ = self.svc._settle_batch(self.group, self.owner, "玩家", self.now, 10)
        self.assertEqual([n for card, n in rows if card.kind == server.KIND_PERSONAL_SP], [1, 2, 3])

    def test_image_failure_returns_snapshots(self):
        self.card()
        with patch.object(server, "render_draw_batch", side_effect=OSError), self.assertLogs(server.log, "ERROR"):
            reply = self.run_slash()
        self.assertEqual(reply["images"], [])
        self.assertEqual(reply["text"].count("NEW"), 1)
        for n in range(2, 11):
            self.assertIn(f"持有 {n} 张", reply["text"])
        self.assertEqual(self.player().total, 10)

    def test_two_connections_only_one_can_spend(self):
        self.card()
        self.balance(10)
        other = self.service()

        def attempt(svc):
            try:
                svc._settle_batch(self.group, self.owner, "玩家", self.now, 10)
                return True
            except server.DrawUnavailable:
                return False

        with ThreadPoolExecutor(2) as workers:
            self.assertEqual(sum(workers.map(attempt, [self.svc, other])), 1)
        self.assertEqual((self.player().total, self.player().charges.total), (10, 0))

    def test_five_sheet_and_spend(self):
        card = self.card()
        reply = self.run_slash(5)
        self.assertIn("【五连成功】新增 1 张，剩余 7 抽", reply["text"])
        self.assertEqual(len(reply["images"]), 1)
        with Image.open(self.root / reply["images"][0][2:]) as sheet:
            self.assertEqual(sheet.size, (1928, 720))
            sheet.load()
        player = self.player()
        self.assertEqual((player.total, player.pity, player.charges.total), (5, 5, 7))
        self.assertEqual(self.db.owned(self.group, self.owner, card.card_id).copies, 5)

    def test_four_not_spent(self):
        self.db.save_player_charges(self.group, self.owner, ChargeState(initialized=True, regen=3, daily_chat=1))
        before = self.player()
        with patch.object(self.db, "record_draw") as record:
            self.assertIn("五连需要 5 次，当前只有 4 次", self.run_slash(5)["text"])
            record.assert_not_called()
        self.assertEqual(self.player(), before)

    def test_five_exhaustion_rolls_back(self):
        card = self.card(supply=3)
        before = self.player()
        self.assertIn("无法完成五连。未扣次数", self.run_slash(5)["text"])
        self.assertEqual(self.player(), before)
        self.assertEqual(self.db.card(self.group, card.card_id).issued, 0)
        self.assertIsNone(self.db.owned(self.group, self.owner, card.card_id))

    def test_five_save_failure_no_second_spend(self):
        self.card()
        with patch.object(self.svc, "_save_render", side_effect=OSError), self.assertLogs(server.log, "ERROR"):
            reply = self.run_slash(5)
        self.assertEqual(reply["images"], [])
        self.assertIn("【五连成功】", reply["text"])
        self.assertEqual(reply["text"].count("NEW"), 1)
        for n in range(2, 6):
            self.assertIn(f"持有 {n} 张", reply["text"])
        self.assertEqual((self.player().total, self.player().charges.total), (5, 7))

    def test_invalid_never_spends(self):
        before = self.player()
        with patch.object(self.db, "record_draw") as record:
            for arg in ("0", "11", "x0", "X11", "-2", "2.5", "x", "x 3", "5 6", "x5 x10", "abc", "9" * 5000):
                reply = self.command("/抽卡 " + arg)
                self.assertIn("1 到 10", reply["text"])
                self.assertIn("未扣次数", reply["text"])
            record.assert_not_called()
        self.assertEqual(self.player(), before)

    def test_single_uses_original_handler(self):
        with patch.object(self.svc, "_act_draw", return_value=server._ok("single")) as single:
            for cmd in ("/抽卡", "/抽卡 1", "/抽卡 x1", "/抽卡 X1"):
                self.assertEqual(self.command(cmd)["text"], "single")
            self.assertEqual(single.await_count, 4)

    def test_other_sizes(self):
        card = self.card()
        total = 0
        for n in (2, 3, 4, 6, 7, 8, 9):
            with self.subTest(count=n):
                self.balance(12)
                reply = self.run_slash(f"X{n}" if n % 2 else n)
                self.assertIn(f"【{server.BATCH_NAMES[n]}成功】", reply["text"])
                self.assertIn(f"剩余 {12 - n} 抽", reply["text"])
                with Image.open(self.root / reply["images"][0][2:]) as sheet:
                    cols = n if n <= 5 else (n + 1) // 2
                    self.assertEqual(sheet.size, (48 + 376 * cols, 720 if n <= 5 else 1324))
                    sheet.load()
                total += n
                self.assertEqual(self.player().total, total)
                self.assertEqual(self.db.owned(self.group, self.owner, card.card_id).copies, total)

    def test_seven_text_fallback(self):
        self.card()
        with patch.object(server, "render_draw_batch", side_effect=OSError), self.assertLogs(server.log, "ERROR"):
            reply = self.run_slash("x7")
        self.assertEqual(reply["images"], [])
        self.assertIn("【七连成功】", reply["text"])
        self.assertIn("持有 7 张", reply["text"])
        self.assertEqual((self.player().total, self.player().charges.total), (7, 5))

    def test_sync_does_not_restore_spent_balance(self):
        self.card()
        other = self.service()

        speech = server.user_speech_days
        # Pause between the activity snapshot and the final merge.
        def spend(*args, **kwargs):
            with patch.object(server, "user_speech_days", speech):
                other._settle_batch(self.group, self.owner, "玩家", self.now, 10)
            return []

        with patch.object(server, "user_speech_days", side_effect=spend) as activity:
            state = self.svc._sync_player_charges(self.group, self.owner, now=self.now)
        activity.assert_called_once()
        self.assertEqual((state.total, self.player().charges.total, self.player().pity), (2, 2, 10))

    def test_single_rechecks_after_sp_await(self):
        deck = self.db.create_deck(group_id=self.group, slug="sp", name="限定", now=self.now.isoformat(),
                                   caps={"personal_sp": True})
        self.card(deck=deck)
        other = self.service()

        async def concurrent_batch(*args, **kwargs):
            self.assertIsNone(self.db._draw_conn)
            self.assertEqual(self.db._tx_depth, 0)
            await asyncio.to_thread(other._settle_batch, self.group, self.owner, "玩家", self.now, 2)
            return server.personal_sp_fields(self.owner, "玩家")

        with patch.object(server, "prepare_personal_sp_fields", side_effect=concurrent_batch) as prep, \
                patch.object(self.svc, "_render_card_to_home", return_value="./single.png"):
            self.assertIn("剩 9 抽", self.run_slash(1)["text"])
        prep.assert_awaited_once()
        self.assertEqual((self.player().total, self.player().pity, self.player().charges.total), (3, 3, 9))
        self.assertEqual(sum(c.kind == server.KIND_PERSONAL_SP for c in self.db.cards(self.group)), 1)

    def test_pg_record_waits_for_batch_and_first_insert(self):
        import os
        import time
        import uuid

        dsn = os.environ.get("GACHA_TEST_PG_DSN", "").strip()
        if not dsn:
            self.skipTest("GACHA_TEST_PG_DSN not set")
        import psycopg
        from .store import GachaStore, NoCharges

        schema = "draw_test_" + uuid.uuid4().hex
        with psycopg.connect(dsn, autocommit=True) as observer:
            try:
                first = GachaStore(dsn=dsn, pg_schema=schema)
                self.addCleanup(first.close)
                second = GachaStore(dsn=dsn, pg_schema=schema, init_schema=False)
                self.addCleanup(second.close)
                self.svc.store = self.db = first
                self.deck = first.create_deck(group_id=self.group, slug="test", name="测试", now=self.now.isoformat())
                card = self.card()
                pid = second._pg_conn.info.backend_pid
                with ThreadPoolExecutor(1) as worker:
                    for existing in (False, True):
                        with self.subTest(existing=existing):
                            self.owner = f"qq_{int(existing)}"
                            if existing:
                                self.balance(10)
                            with first.draw_transaction(self.group, self.owner):
                                future = worker.submit(second.record_draw, group_id=self.group, owner_id=self.owner,
                                                       card=card, pity_after=1, now=self.now.isoformat())
                                # Establish real contention before spending, not a timing guess.
                                deadline = time.monotonic() + 5
                                while first._pg_conn.info.backend_pid not in observer.execute(
                                        "SELECT pg_blocking_pids(%s)", (pid,)).fetchone()[0]:
                                    if future.done():
                                        future.result()
                                        self.fail("record_draw bypassed player lock")
                                    self.assertLess(time.monotonic(), deadline)
                                    time.sleep(0.01)
                                self.svc._settle_batch(self.group, self.owner, "玩家", self.now, 10 if existing else 2)
                            if existing:
                                with self.assertRaises(NoCharges):
                                    future.result(timeout=5)
                            else:
                                future.result(timeout=5)
                            n = 10 if existing else 3
                            player = self.player()
                            self.assertEqual((player.total, player.pity, player.charges.total), (n, n, 0))
                            self.assertEqual(first.owned(self.group, self.owner, card.card_id).copies, n)
            finally:
                observer.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')

    def test_sp_preparation_yields_to_new_pity_guarantee(self):
        deck = self.db.create_deck(group_id=self.group, slug="sp", name="限定", now=self.now.isoformat(),
                                   caps={"personal_sp": True})
        self.card(deck=deck)
        with self.db._connect() as conn:
            conn.execute("UPDATE players SET pity = ?", (server.PITY_AT - 3,))
        other = self.service()

        async def reach_pity(*args, **kwargs):
            await asyncio.to_thread(other._settle_batch, self.group, self.owner, "玩家", self.now, 2)
            self.card("SSR", supply=1, deck=deck)
            return server.personal_sp_fields(self.owner, "玩家")

        with patch.object(server, "prepare_personal_sp_fields", side_effect=reach_pity) as prep, \
                patch.object(self.svc, "_render_card_to_home", return_value="./single.png") as render:
            self.run_slash(1)
        prep.assert_awaited_once()
        self.assertEqual(render.await_args.args[0].rarity, "SSR")
        self.assertEqual((self.player().pity, self.player().charges.total), (0, 9))

    def test_max_star_duplicates_convert_to_astral_shards_and_auto_exchange_in_batch(self):
        card = self.card()
        # Give player 3★ maxed card with 1 copy
        self.db.grant(group_id=self.group, owner_id=self.owner, card_id=card.card_id, now=self.now.isoformat())
        self.db.grant(group_id=self.group, owner_id=self.owner, card_id=card.card_id, now=self.now.isoformat())
        self.db.grant(group_id=self.group, owner_id=self.owner, card_id=card.card_id, now=self.now.isoformat())
        self.assertEqual(self.db.star_up(group_id=self.group, owner_id=self.owner, card_id=card.card_id, note="2星"), 2)
        self.assertEqual(self.db.star_up(group_id=self.group, owner_id=self.owner, card_id=card.card_id, note="3星"), 3)
        self.assertEqual(self.db.owned(self.group, self.owner, card.card_id).copies, 1)

        # Single draw hitting maxed 3★ card converts directly into shard 1/3 without increasing copies
        with patch.object(self.svc, "_render_card_to_home", return_value="./single.png"):
            r1 = self.command("/抽卡")
        self.assertIn("星象碎片 +1", r1["text"])
        self.assertIn("1/3", r1["text"])
        self.assertEqual(self.db.owned(self.group, self.owner, card.card_id).copies, 1)
        self.assertEqual(self.player().charges.astral_shards, 1)
        self.assertEqual(self.player().charges.total, 11)

        # 5-pull batch hitting the same 3★ card 5 times:
        # 1 existing + 5 gained = 6 shards -> auto-exchanges +2 independent bonus draws, 0/3 shards left!
        # Remaining draws: 11 - 5 + 2 = 8!
        r5 = self.run_slash(5)
        self.assertIn("新增 0 张，剩余 8 抽", r5["text"])
        self.assertIn("星象碎片 +5", r5["text"])
        self.assertIn("已自动兑 +2 抽", r5["text"])
        self.assertEqual(self.db.owned(self.group, self.owner, card.card_id).copies, 1)
        p = self.player()
        self.assertEqual(p.charges.astral_shards, 0)
        self.assertEqual(p.charges.total, 8)
        self.assertEqual(len(r5["images"]), 1)
        with Image.open(self.root / r5["images"][0][2:]) as sheet:
            sheet.load()
