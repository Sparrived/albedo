"""Offline unit tests for mcp/pet/server.py (MCP tools, DND, permissions, WS relay & webhook)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from starlette.testclient import TestClient

import mcp.pet.server as ps


class _FakeWS:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, payload: dict) -> None:
        self.sent.append(payload)


class TestPetBridgeHub(unittest.TestCase):
    def test_permissions(self):
        self.assertTrue(ps.caller_has_pet_access(True, "qq:group:123"))
        self.assertTrue(ps.caller_has_pet_access(False, "internal"))
        self.assertTrue(ps.caller_has_pet_access(False, "pet:desktop"))
        self.assertFalse(ps.caller_has_pet_access(False, "qq:group:123"))

    def test_say_emote_dress_and_dnd(self):
        async def run():
            with tempfile.TemporaryDirectory() as td:
                hub = ps.PetBridgeHub(data_dir=Path(td), webhook_url="")
                # Offline check
                res_off = await hub.call_tool("pet_say", {"text": "你好"}, is_master=True, channel="internal")
                self.assertTrue(res_off.get("isError"))

                ws = _FakeWS()
                await hub.register_client(ws)
                self.assertEqual(ws.sent[0]["type"], "welcome")

                # Say with mood
                res_say = await hub.call_tool(
                    "pet_say",
                    {"text": "临雀晚上好呀！", "mood": "cat", "sparkle": True},
                    is_master=True,
                    channel="pet:desktop",
                )
                self.assertFalse(res_say.get("isError", False))
                self.assertEqual(ws.sent[-1]["type"], "say")
                self.assertEqual(ws.sent[-1]["mood"], "cat")
                self.assertTrue(ws.sent[-1]["sparkle"])

                # DND blocks proactive say, but allows direct reply
                await hub.handle_client_message(ws, {"type": "state_update", "dnd": True})
                res_pro = await hub.call_tool(
                    "pet_say",
                    {"text": "主动敲敲你", "proactive": True},
                    is_master=True,
                    channel="internal",
                )
                self.assertTrue(res_pro.get("isError"))
                res_reply = await hub.call_tool(
                    "pet_say",
                    {"text": "这是回复", "proactive": False},
                    is_master=True,
                    channel="pet:desktop",
                )
                self.assertFalse(res_reply.get("isError", False))

                # Dress & Emote
                res_dress = await hub.call_tool(
                    "pet_dress", {"preset": "casual", "cam": "half"}, is_master=True, channel="pet:desktop"
                )
                self.assertFalse(res_dress.get("isError", False))
                self.assertEqual(hub.state["outfit"], "casual")
                self.assertEqual(hub.state["cam"], "half")

                # Non-master group caller rejected
                res_deny = await hub.call_tool(
                    "pet_emote", {"ear_bounce": True}, is_master=False, channel="qq:group:999"
                )
                self.assertTrue(res_deny.get("isError"))

                # Persistence check
                hub2 = ps.PetBridgeHub(data_dir=Path(td), webhook_url="")
                self.assertEqual(len(hub2.history), 2)
                self.assertEqual(hub2.history[0]["text"], "临雀晚上好呀！")

        asyncio.run(run())

    def test_user_chat_forwards_to_webhook(self):
        async def run():
            hub = ps.PetBridgeHub(data_dir=None, webhook_url="http://127.0.0.1:8930/event")
            ws = _FakeWS()
            await hub.register_client(ws)
            with patch.object(hub, "notify_albedo", new=AsyncMock(return_value=(True, "HTTP 202"))) as mock_notify:
                await hub.handle_client_message(ws, {"type": "user_chat", "text": "月白吃晚饭了吗？"})
                mock_notify.assert_awaited_once()
                kwargs = mock_notify.call_args.kwargs
                self.assertEqual(kwargs["content"], "月白吃晚饭了吗？")
                self.assertEqual(kwargs["kind"], "message")
                self.assertTrue(kwargs["is_master"])
                self.assertEqual(ws.sent[-1]["type"], "chat_ack")

        asyncio.run(run())

    def test_starlette_http_and_ws_flow(self):
        orig_hub = ps.hub
        orig_mcp_tok = ps.MCP_TOKEN
        orig_cli_tok = ps.CLIENT_TOKEN
        try:
            ps.hub = ps.PetBridgeHub(data_dir=None, webhook_url="")
            ps.MCP_TOKEN = "secret-mcp"
            ps.CLIENT_TOKEN = "secret-cli"
            client = TestClient(ps.app)

            # Unauthorized MCP rejected
            r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            self.assertEqual(r.status_code, 401)

            # Authorized tools/list
            r = client.post(
                "/mcp",
                headers={"Authorization": "Bearer secret-mcp"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
            self.assertEqual(r.status_code, 200)
            tool_names = [t["name"] for t in r.json()["result"]["tools"]]
            self.assertEqual(tool_names, ["pet_status", "pet_say", "pet_emote", "pet_dress"])

            # Connect desktop pet WS with token
            with client.websocket_connect("/ws/pet?token=secret-cli") as ws:
                welcome = ws.receive_json()
                self.assertEqual(welcome["type"], "welcome")

                # Health reports online=True
                h = client.get("/health").json()
                self.assertTrue(h["online"])
                self.assertEqual(h["connected_clients"], 1)

                # Call pet_say over MCP and verify WS client receives it!
                call_resp = client.post(
                    "/mcp",
                    headers={
                        "Authorization": "Bearer secret-mcp",
                        "X-Albedo-Master": "true",
                        "X-Albedo-Channel": "pet:desktop",
                    },
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "pet_say", "arguments": {"text": "喵呜~在写代码嘛？", "mood": "happy"}},
                    },
                )
                self.assertEqual(call_resp.status_code, 200)
                pushed = ws.receive_json()
                self.assertEqual(pushed["type"], "say")
                self.assertEqual(pushed["text"], "喵呜~在写代码嘛？")
            # Verify custom character metadata & arbitrary preset validation!
            with client.websocket_connect("/ws/pet?token=secret-cli") as ws2:
                ws2.receive_json()
                ws2.send_json({
                    "type": "hello",
                    "client": "albedo-pet",
                    "character": {
                        "id": "miko",
                        "name": "小巫女",
                        "presets": [{"id": "shrine", "label": "巫女服"}, {"id": "winter", "label": "冬装"}],
                        "moods": ["happy", "neutral"],
                    },
                })
                st_resp = client.post(
                    "/mcp",
                    headers={"Authorization": "Bearer secret-mcp", "X-Albedo-Master": "true", "X-Albedo-Channel": "pet:desktop"},
                    json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "pet_status", "arguments": {}}},
                ).json()
                st_data = json.loads(st_resp["result"]["content"][0]["text"])
                self.assertEqual(st_data["character"]["name"], "小巫女")

                ok_dress = client.post(
                    "/mcp",
                    headers={"Authorization": "Bearer secret-mcp", "X-Albedo-Master": "true", "X-Albedo-Channel": "pet:desktop"},
                    json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "pet_dress", "arguments": {"preset": "winter"}}},
                ).json()
                self.assertFalse(ok_dress["result"].get("isError", False))

                bad_dress = client.post(
                    "/mcp",
                    headers={"Authorization": "Bearer secret-mcp", "X-Albedo-Master": "true", "X-Albedo-Channel": "pet:desktop"},
                    json={"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "pet_dress", "arguments": {"preset": "nonexistent"}}},
                ).json()
                self.assertTrue(bad_dress["result"].get("isError", False))
        finally:
            ps.hub = orig_hub
            ps.MCP_TOKEN = orig_mcp_tok
            ps.CLIENT_TOKEN = orig_cli_tok


if __name__ == "__main__":
    unittest.main()
