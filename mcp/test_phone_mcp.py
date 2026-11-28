"""Unit tests for mcp/phone_mcp.py (offline, no real device required)."""

from __future__ import annotations

import asyncio
import base64
import json
import unittest

from PIL import Image

import mcp.phone_mcp as pm


class _FakeRequest:
    def __init__(self, payload: dict, headers: dict[str, str] | None = None):
        self._payload = payload
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}

    async def json(self):
        return self._payload


SAMPLE_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node index="0" text="" class="android.widget.FrameLayout" clickable="false" bounds="[0,0][1220,2712]">
    <node index="1" text="" content-desc="" class="android.widget.LinearLayout" clickable="true" bounds="[40,160][1180,320]">
      <node index="0" text="猫猫今天也在写代码" class="android.widget.TextView" clickable="false" bounds="[60,180][900,260]" />
      <node index="1" text="UP主·月白" class="android.widget.TextView" clickable="false" bounds="[60,265][500,310]" />
    </node>
    <node index="2" text="" content-desc="搜索" resource-id="tv.danmaku.bili:id/search_box" class="android.widget.EditText" clickable="true" bounds="[40,60][1000,140]" />
    <node index="3" text="不可见元素" class="android.widget.TextView" clickable="true" enabled="false" bounds="[0,0][100,100]" />
    <node index="4" text="离屏元素" class="android.widget.TextView" clickable="true" bounds="[0,2800][500,2900]" />
    <node index="5" text="这是一段纯阅读正文" class="android.widget.TextView" clickable="false" bounds="[40,400][1100,500]" />
  </node>
</hierarchy>
"""


class TestPhoneMCPHelpers(unittest.TestCase):
    def test_parse_hierarchy_xml_prunes_and_propagates_labels(self):
        elements, readable = pm.parse_hierarchy_xml(SAMPLE_XML, screen_w=1220, screen_h=2712)
        self.assertEqual(len(elements), 2)
        # Clickable container inherits descendant text
        self.assertEqual(elements[0].ref, "e1")
        self.assertIn("猫猫今天也在写代码", elements[0].label)
        self.assertIn("UP主·月白", elements[0].label)
        self.assertEqual((elements[0].cx, elements[0].cy), (610, 240))
        # Editable search box
        self.assertEqual(elements[1].ref, "e2")
        self.assertEqual(elements[1].kind, "input")
        self.assertTrue(elements[1].editable)
        self.assertEqual(elements[1].label, "搜索")
        # Non-clickable body text lands in readable list; disabled/offscreen excluded
        self.assertIn("这是一段纯阅读正文", readable)
        self.assertNotIn("不可见元素", readable)
        self.assertNotIn("离屏元素", readable)

    def test_package_blocklist_and_allowlist(self):
        self.assertTrue(pm.is_package_blocked("com.android.settings"))
        self.assertTrue(pm.is_package_blocked("com.tencent.mm"))
        self.assertTrue(pm.is_package_blocked("com.eg.android.AlipayGphone"))
        self.assertTrue(pm.is_package_blocked("com.mipay.wallet"))
        self.assertTrue(pm.is_package_blocked("com.xiaomi.account"))
        self.assertFalse(pm.is_package_blocked("tv.danmaku.bili"))
        self.assertFalse(pm.is_package_blocked("com.xingin.xhs"))
        # Strict allowlist mode
        self.assertFalse(pm.is_package_blocked("tv.danmaku.bili", allowlist=("tv.danmaku.bili",)))
        self.assertTrue(pm.is_package_blocked("com.xingin.xhs", allowlist=("tv.danmaku.bili",)))

    def test_caller_permission_tiers(self):
        # Master and internal autonomous wander have write access
        self.assertTrue(pm.caller_has_write_access(True, "qq:group:123"))
        self.assertTrue(pm.caller_has_write_access(True, "qq:private:10001"))
        self.assertTrue(pm.caller_has_write_access(False, "internal"))
        # Group non-master can browse & watch non-blocked apps, while notifications & file transfer stay master-only
        self.assertFalse(pm.caller_has_write_access(False, "qq:group:123"))
        self.assertFalse(pm.tool_requires_write("screen", {}))
        self.assertFalse(pm.tool_requires_write("watch", {"seconds": 15}))
        self.assertFalse(pm.tool_requires_write("tap", {"ref": "e1"}))
        self.assertFalse(pm.tool_requires_write("swipe", {"direction": "up"}))
        self.assertFalse(pm.tool_requires_write("type", {"text": "猫猫"}))
        self.assertFalse(pm.tool_requires_write("app", {"action": "open", "query": "b站"}))
        self.assertTrue(pm.tool_requires_write("notifications", {}))
        self.assertTrue(pm.tool_requires_write("file", {"action": "list"}))

    def test_mdns_parsing_and_base64_and_jpeg(self):
        out = (
            "List of discovered mdns services\n"
            "adb-47d4c3cd-xyz\t_adb-tls-connect._tcp\t192.168.2.53:39123\n"
            "adb-other\t_adb-tls-connect._tcp\t192.168.2.99:41000\n"
        )
        self.assertEqual(pm.parse_mdns_endpoint(out, "192.168.2.53"), "192.168.2.53:39123")
        self.assertEqual(pm.parse_mdns_endpoint("", "192.168.2.53"), None)

        b64 = pm.encode_adb_b64("猫猫月白🐱")
        self.assertEqual(base64.b64decode(b64).decode("utf-8"), "猫猫月白🐱")

        img = Image.new("RGB", (1220, 2712), color=(120, 180, 220))
        jpeg = pm.compress_screenshot_jpeg(img, max_width=540, quality=72)
        self.assertTrue(jpeg.startswith(b"\xff\xd8"))
        out_img = Image.open(pm.io.BytesIO(jpeg))
        self.assertEqual(out_img.width, 540)

    def test_notifications_filter_sensitive_and_otp(self):
        dump = """
          NotificationRecord(0x1 pkg=tv.danmaku.bili user=UserHandle{0} id=1)
            android.title=String (哔哩哔哩)
            android.text=String (你关注的UP主更新了视频)
          NotificationRecord(0x2 pkg=com.android.mms user=UserHandle{0} id=2)
            android.title=String (短信)
            android.text=String (您的验证码是 123456)
          NotificationRecord(0x3 pkg=com.xingin.xhs user=UserHandle{0} id=3)
            android.title=String (小红书)
            android.text=String (登录验证码 654321，5分钟内有效)
        """
        items = pm.parse_notifications_dump(dump, limit=10)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["package"], "tv.danmaku.bili")

    def test_mcp_http_auth_tools_list_and_group_guard(self):
        orig_token = pm.TOKEN
        try:
            pm.TOKEN = "secret-test-token"

            def call(payload: dict, headers: dict[str, str] | None = None):
                resp = asyncio.run(pm.handle_mcp(_FakeRequest(payload, headers)))
                return resp.status_code, json.loads(resp.body.decode("utf-8"))

            # Missing bearer -> 401
            code, _ = call({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            self.assertEqual(code, 401)

            headers = {"Authorization": "Bearer secret-test-token"}
            # Initialize
            code, body = call({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, headers)
            self.assertEqual(code, 200)
            self.assertEqual(body["result"]["serverInfo"]["name"], "albedo-phone-mcp")

            # Tools list -> 10 tools (including file & watch)
            code, body = call({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers)
            self.assertEqual(code, 200)
            names = [t["name"] for t in body["result"]["tools"]]
            self.assertEqual(names, ["screen", "tap", "swipe", "type", "key", "app", "batch", "notifications", "file", "watch"])

            # Group non-master notifications / file -> rejected by privacy guard before touching ADB
            for tname, targs in [("notifications", {}), ("file", {"action": "list"})]:
                code, body = call(
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": tname, "arguments": targs}},
                    {**headers, "X-Albedo-Master": "false", "X-Albedo-Channel": "qq:group:999"},
                )
                self.assertEqual(code, 200)
                self.assertTrue(body["result"]["isError"])
                self.assertIn("隐私", body["result"]["content"][0]["text"])

            # X-Albedo-Master: true (Albedo Go's actual header value) must pass permission guard!
            self.assertTrue(pm.caller_has_write_access(True, "qq:group:999"))
        finally:
            pm.TOKEN = orig_token

    def test_storyboard_3x4_portrait_and_4x3_landscape(self):
        # 12 portrait frames -> 3x4 grid
        portrait_frames = [(i * 1.2, Image.new("RGB", (540, 1200), color=(20 * i, 100, 180))) for i in range(12)]
        jpeg, cols, rows = pm.build_storyboard_jpeg(portrait_frames)
        self.assertEqual((cols, rows), (3, 4))
        self.assertTrue(jpeg.startswith(b"\xff\xd8"))
        out = Image.open(pm.io.BytesIO(jpeg))
        self.assertGreater(out.height, out.width)

        # 12 landscape frames -> 4x3 grid
        land_frames = [(i * 1.2, Image.new("RGB", (1280, 720), color=(180, 20 * i, 100))) for i in range(12)]
        jpeg2, cols2, rows2 = pm.build_storyboard_jpeg(land_frames)
        self.assertEqual((cols2, rows2), (4, 3))
        out2 = Image.open(pm.io.BytesIO(jpeg2))
        self.assertGreater(out2.width, out2.height)

    def test_file_transfer_path_sandboxes_and_routing(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            assets = Path(tmp) / "assets"
            (home / "pics").mkdir(parents=True)
            (home / ".config" / "gh").mkdir(parents=True)
            (assets / "portraits").mkdir(parents=True)

            # Valid home path
            p, disp = pm.resolve_local_file("~/pics/avatar.png", for_write=False, home_dir=str(home), assets_dir=str(assets))
            self.assertEqual(disp, "~/pics/avatar.png")
            self.assertEqual(p, (home / "pics" / "avatar.png").resolve())

            # Read-only assets portrait push allowed; write to assets rejected
            p, disp = pm.resolve_local_file("assets/portraits/yuebai.png", for_write=False, home_dir=str(home), assets_dir=str(assets))
            self.assertEqual(disp, "assets/portraits/yuebai.png")
            with self.assertRaises(RuntimeError):
                pm.resolve_local_file("/app/data/yuebai/assets/portraits/x.png", for_write=True, home_dir=str(home), assets_dir=str(assets))

            # Traversal & sensitive dotfiles blocked
            with self.assertRaises(RuntimeError):
                pm.resolve_local_file("~/../etc/passwd", for_write=False, home_dir=str(home), assets_dir=str(assets))
            with self.assertRaises(RuntimeError):
                pm.resolve_local_file("~/.config/gh/hosts.yml", for_write=False, home_dir=str(home), assets_dir=str(assets))
            with self.assertRaises(RuntimeError):
                pm.resolve_local_file("~/.env", for_write=False, home_dir=str(home), assets_dir=str(assets))

            # Android path normalization & guardrails
            self.assertEqual(pm.normalize_android_path("/storage/emulated/0/DCIM/Camera/a.jpg"), "/sdcard/DCIM/Camera/a.jpg")
            self.assertEqual(pm.default_android_dest("cat.png"), "/sdcard/Pictures/Albedo/cat.png")
            self.assertEqual(pm.default_android_dest("clip.mp4"), "/sdcard/Movies/Albedo/clip.mp4")
            self.assertEqual(pm.default_android_dest("doc.pdf"), "/sdcard/Download/Albedo/doc.pdf")
            self.assertTrue(pm.is_albedo_managed_android_path("/sdcard/Pictures/Albedo/cat.png"))
            self.assertFalse(pm.is_albedo_managed_android_path("/sdcard/DCIM/Camera/personal.jpg"))
            with self.assertRaises(RuntimeError):
                pm.normalize_android_path("/sdcard/../data/system")
            with self.assertRaises(RuntimeError):
                pm.normalize_android_path("/sdcard/Android/data/com.tencent.mm")

    def test_xiaomi_app_store_alias(self):
        self.assertEqual(pm.resolve_app_package("应用商店", []), "com.xiaomi.market")
        m = pm.RESUMED_ACT_RE.search(
            "topResumedActivity=ActivityRecord{205972078 u0 tv.danmaku.bili/.ui.answer.AnswerActivity t123}"
        )
        self.assertIsNotNone(m)
        self.assertEqual((m.group(1), m.group(2)), ("tv.danmaku.bili", ".ui.answer.AnswerActivity"))

    def test_detect_video_player_crop_and_watch_snapshot(self):
        import tempfile
        from pathlib import Path

        # Synthetic portrait Bilibili-like frames: top ~28% actively changes, bottom 72% static comments
        portrait_embedded = []
        for i in range(6):
            im = Image.new("RGB", (486, 1080), color=(240, 240, 240))
            draw = pm.ImageDraw.Draw(im)
            # Moving video player in y=[80, 353] (16:9 box inside portrait phone)
            draw.rectangle([0, 80, 486, 353], fill=(20 + i * 35, 60 + i * 25, 190 - i * 20))
            draw.rectangle([40 + i * 50, 120, 160 + i * 50, 300], fill=(250, 210 - i * 20, 40))
            portrait_embedded.append((i * 2.0, im))

        box = pm.detect_video_player_crop(portrait_embedded)
        self.assertIsNotNone(box)
        l, t, r, b = box
        self.assertEqual((l, r), (0, 486))
        self.assertLessEqual(abs(t - 80), 20)
        self.assertLessEqual(abs(b - 353), 20)
        cropped = [(ts, im.crop(box)) for ts, im in portrait_embedded]
        _, cols, rows = pm.build_storyboard_jpeg(cropped)
        self.assertGreater(cropped[0][1].width, cropped[0][1].height)

        # Fullscreen vertical video (Douyin-like: whole screen changing) -> must NOT crop
        fullscreen_vert = [
            (i * 2.0, Image.new("RGB", (486, 1080), color=(30 * i, 180 - 20 * i, 90 + 15 * i)))
            for i in range(6)
        ]
        self.assertIsNone(pm.detect_video_player_crop(fullscreen_vert))

        # Landscape video -> must NOT crop
        landscape = [
            (i * 2.0, Image.new("RGB", (1080, 486), color=(30 * i, 100, 200)))
            for i in range(6)
        ]
        self.assertIsNone(pm.detect_video_player_crop(landscape))

        # Single-frame share snapshot saved cleanly under ~/phone_files/
        with tempfile.TemporaryDirectory() as tmp:
            rel = pm.save_watch_snapshot(cropped[2][1], home_dir=tmp)
            self.assertIsNotNone(rel)
            self.assertTrue(rel.startswith("~/phone_files/watch_snap_"))
            saved = Path(tmp) / rel[2:]
            self.assertTrue(saved.is_file())


if __name__ == "__main__":
    unittest.main()
