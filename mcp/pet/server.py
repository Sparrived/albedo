#!/usr/bin/env python3
"""Albedo Desktop Pet MCP Bridge Server (pet-mcp).

Architecture:
  - Exposes Streamable HTTP JSON-RPC `/mcp` on 127.0.0.1:8939 (Bearer auth) for Albedo.
  - Exposes Reverse WebSocket `/ws/pet` (Bearer / query token auth) so the user's local
    lightweight Rust desktop pet (`yuebai-pet`) dials OUT to the server (works through NAT).
  - Forwards desktop user chats & interactions to Albedo's local webhook
    (`POST http://127.0.0.1:8930/event`) so Yuebai immediately wakes up and responds via
    `pet_say` / `pet_emote` / `pet_dress`.

Trust boundary:
  - Caller authority comes ONLY from Albedo's trusted HTTP headers (`X-Albedo-Master`,
    `X-Albedo-Channel`), never from LLM tool arguments.
  - Only Master turns or internal/pet turns can control the Master's local desktop pet.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import os
import time
import urllib.request
import uuid
from collections import deque
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [pet-mcp] %(message)s",
)
log = logging.getLogger("pet-mcp")

HOST = os.environ.get("PET_MCP_HOST", "127.0.0.1").strip()
PORT = int(os.environ.get("PET_MCP_PORT", "8939"))
MCP_TOKEN = (os.environ.get("PET_MCP_TOKEN") or os.environ.get("ALBEDO_PET_MCP_TOKEN") or "").strip()
CLIENT_TOKEN = (
    os.environ.get("PET_CLIENT_TOKEN")
    or os.environ.get("ALBEDO_PET_CLIENT_TOKEN")
    or MCP_TOKEN
).strip()
WEBHOOK_URL = (
    os.environ.get("PET_WEBHOOK_URL")
    or os.environ.get("ALBEDO_WEBHOOK_URL")
    or "http://127.0.0.1:8930/event"
).strip()
WEBHOOK_SECRET = os.environ.get("ALBEDO_WEBHOOK_SECRET", "").strip()
DATA_DIR = Path(os.environ.get("PET_DATA_DIR", "/data/pet"))
INTERACT_COOLDOWN_SEC = float(os.environ.get("PET_INTERACT_COOLDOWN_SEC", "18"))
DEFAULT_PET_NAME = (os.environ.get("PET_NAME") or "桌宠").strip()
DEFAULT_OWNER_NAME = (os.environ.get("PET_OWNER_NAME") or "主人").strip()
MAX_HISTORY = 40

VALID_CAMS = ("full", "half", "bust")

TOOLS: list[dict[str, Any]] = [
    {
        "name": "pet_status",
        "description": (
            "查询本机桌面宠物的实时在线状态、当前加载的角色与可用装扮/表情列表、是否开启勿扰模式（DND）、"
            "当前状态以及最近几条桌面聊天记录。主动向桌面搭话前建议先调用本工具确认在线且未开启勿扰。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "history_limit": {
                    "type": "integer",
                    "description": "返回最近几条桌面聊天记录（默认 6，最多 20）",
                    "minimum": 0,
                    "maximum": 20,
                }
            },
        },
    },
    {
        "name": "pet_say",
        "description": (
            "让本机桌面宠物在用户电脑桌面上弹出半透明气泡说话，并自动配合表情、口型动画与互动反馈。"
            "既可用于回复用户在桌宠上发来的聊天，也可在自唤醒/闲暇时主动到桌面搭话。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": "要在桌面气泡里说的话（建议自然简短、像在桌边聊天，1~260字）",
                },
                "mood": {
                    "type": "string",
                    "description": "说话时切换的表情 ID（常见值：happy / cat / surprised / neutral，或角色自定义的 mood ID）",
                },
                "ear_bounce": {
                    "type": "boolean",
                    "description": "是否触发耳朵/呆毛轻弹（默认 true）",
                },
                "jelly_blink": {
                    "type": "boolean",
                    "description": "是否触发一次果冻眨眼（默认 false）",
                },
                "sparkle": {
                    "type": "boolean",
                    "description": "是否在头顶冒出小星星/爱心特效（默认 false）",
                },
                "duration_sec": {
                    "type": "number",
                    "description": "气泡自动淡出前的停留秒数（不填则按字数自动估算 6~18 秒）",
                    "minimum": 3,
                    "maximum": 60,
                },
                "proactive": {
                    "type": "boolean",
                    "description": "如果是主动搭话（非回复用户刚发的消息）请设为 true；开启勿扰模式时会自动拦截",
                },
            },
            "required": ["text"],
        },
    },
    {
        "name": "pet_emote",
        "description": "让本机桌面宠物做出表情或可爱动作（切表情、轻弹耳朵、果冻眨眼、冒爱心星星），不弹出文字气泡。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mood": {
                    "type": "string",
                    "description": "切换的表情 ID（如 happy / cat / surprised / neutral）",
                },
                "ear_bounce": {
                    "type": "boolean",
                    "description": "是否触发耳朵/呆毛轻弹",
                },
                "jelly_blink": {
                    "type": "boolean",
                    "description": "是否触发果冻眨眼",
                },
                "sparkle": {
                    "type": "boolean",
                    "description": "是否触发摸头开心爱心/星星特效",
                },
            },
        },
    },
    {
        "name": "pet_dress",
        "description": "切换本机桌面宠物的装扮预设、发型、服装、配饰或镜头取景（可用预设可通过 pet_status 查询）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "preset": {
                    "type": "string",
                    "description": "一键整套换装的预设 ID（如当前角色包 manifest.json 中定义的 preset id）",
                },
                "hair": {"type": "string", "description": "发型 ID"},
                "outfit": {"type": "string", "description": "服装 ID"},
                "acc": {"type": "boolean", "description": "配饰开关"},
                "ears": {"type": "boolean", "description": "动物耳开关"},
                "tail": {"type": "boolean", "description": "尾巴开关"},
                "cam": {"type": "string", "enum": list(VALID_CAMS), "description": "镜头取景：full/half/bust"},
            },
        },
    },
]


def caller_has_pet_access(is_master: bool, channel: str) -> bool:
    """Only Master, internal autonomous turns, or pet:desktop turns may control Master's desktop pet."""
    if is_master:
        return True
    ch = (channel or "").strip().lower()
    return ch in ("", "internal", "pet:desktop") or ch.startswith("pet:")


def estimate_duration_sec(text: str) -> float:
    n = len(text.strip())
    return round(max(6.0, min(18.0, 4.5 + n * 0.14)), 1)


def _post_webhook_sync(url: str, secret: str, payload: dict[str, Any]) -> tuple[bool, str]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return (200 <= resp.status < 300), f"HTTP {resp.status}"
    except Exception as exc:
        return False, str(exc)


class PetBridgeHub:
    """Manages connected local desktop pet client(s), persisted chat history, and webhook dispatch."""

    def __init__(
        self,
        *,
        data_dir: Path | None = None,
        webhook_url: str = WEBHOOK_URL,
        webhook_secret: str = WEBHOOK_SECRET,
        interact_cooldown_sec: float = INTERACT_COOLDOWN_SEC,
    ) -> None:
        self.data_dir = data_dir
        self.webhook_url = webhook_url
        self.webhook_secret = webhook_secret
        self.interact_cooldown_sec = interact_cooldown_sec

        self._clients: set[WebSocket] = set()
        self._client_meta: dict[WebSocket, dict[str, Any]] = {}
        self.character: dict[str, Any] = {
            "id": "default",
            "name": DEFAULT_PET_NAME,
            "presets": [],
            "moods": ["happy", "cat", "surprised", "neutral"],
        }
        self.owner_name: str = DEFAULT_OWNER_NAME
        self.dnd: bool = False
        self.last_seen_ts: float = 0.0
        self.last_user_chat_ts: float = 0.0
        self.last_interact_notify_ts: float = 0.0
        self.state: dict[str, Any] = {
            "preset": "default",
            "hair": "default",
            "outfit": "default",
            "acc": True,
            "ears": True,
            "tail": True,
            "mood": "happy",
            "cam": "full",
        }
        self.history: deque[dict[str, Any]] = deque(maxlen=MAX_HISTORY)
        self._load_history()

    @property
    def pet_name(self) -> str:
        return str(self.character.get("name") or DEFAULT_PET_NAME)

    def _history_path(self) -> Path | None:
        if self.data_dir is None:
            return None
        return self.data_dir / "pet_history.json"

    def _load_history(self) -> None:
        p = self._history_path()
        if not p or not p.exists():
            return
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                for item in raw[-MAX_HISTORY:]:
                    if isinstance(item, dict) and item.get("text"):
                        self.history.append(item)
        except Exception as exc:
            log.warning("failed to load pet history: %s", exc)

    def _save_history(self) -> None:
        p = self._history_path()
        if not p:
            return
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(list(self.history), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp.replace(p)
        except Exception as exc:
            log.warning("failed to save pet history: %s", exc)

    def append_history(self, role: str, text: str, mood: str | None = None, msg_id: str | None = None) -> dict[str, Any]:
        entry = {
            "id": msg_id or uuid.uuid4().hex[:12],
            "role": role,  # "user" | "assistant"
            "text": text,
            "mood": mood or self.state.get("mood", "happy"),
            "ts": int(time.time() * 1000),
        }
        self.history.append(entry)
        self._save_history()
        return entry

    @property
    def online(self) -> bool:
        return len(self._clients) > 0

    async def register_client(self, ws: WebSocket, meta: dict[str, Any] | None = None) -> None:
        self._clients.add(ws)
        self._client_meta[ws] = meta or {"client": "yuebai-pet", "connected_at": time.time()}
        self.last_seen_ts = time.time()
        await ws.send_json({
            "type": "welcome",
            "state": dict(self.state),
            "dnd": self.dnd,
            "history": list(self.history)[-20:],
            "ts": int(time.time() * 1000),
        })

    def unregister_client(self, ws: WebSocket) -> None:
        self._clients.discard(ws)
        self._client_meta.pop(ws, None)
        self.last_seen_ts = time.time()

    async def broadcast(self, payload: dict[str, Any]) -> int:
        if not self._clients:
            return 0
        dead: list[WebSocket] = []
        sent = 0
        for ws in list(self._clients):
            try:
                await ws.send_json(payload)
                sent += 1
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.unregister_client(ws)
        return sent

    async def handle_client_message(self, ws: WebSocket, msg: dict[str, Any]) -> None:
        self.last_seen_ts = time.time()
        mtype = str(msg.get("type") or "").strip()

        if mtype == "ping":
            await ws.send_json({"type": "pong", "ts": int(time.time() * 1000)})
            return

        if mtype == "hello":
            meta = self._client_meta.setdefault(ws, {})
            meta["client"] = str(msg.get("client") or "albedo-pet")
            meta["version"] = str(msg.get("version") or "0.5.0")
            if isinstance(msg.get("character"), dict):
                ch = msg["character"]
                self.character = {
                    "id": str(ch.get("id") or "default"),
                    "name": str(ch.get("name") or DEFAULT_PET_NAME),
                    "presets": ch.get("presets") if isinstance(ch.get("presets"), list) else [],
                    "moods": ch.get("moods") if isinstance(ch.get("moods"), list) else ["happy", "cat", "surprised", "neutral"],
                    "features": ch.get("features") if isinstance(ch.get("features"), dict) else {},
                }
            if isinstance(msg.get("dnd"), bool):
                self.dnd = msg["dnd"]
            if isinstance(msg.get("state"), dict):
                self._merge_state(msg["state"])
            log.info(
                "desktop pet hello: client=%s version=%s char=%s dnd=%s",
                meta["client"],
                meta["version"],
                self.pet_name,
                self.dnd,
            )
            return

        if mtype == "state_update":
            if isinstance(msg.get("dnd"), bool):
                self.dnd = msg["dnd"]
            if isinstance(msg.get("state"), dict):
                self._merge_state(msg["state"])
            return

        if mtype == "user_chat":
            text = str(msg.get("text") or "").strip()
            if not text:
                return
            if len(text) > 1000:
                text = text[:1000]
            actor_name = str(msg.get("user_name") or "").strip() or self.owner_name
            msg_id = str(msg.get("id") or uuid.uuid4().hex[:12])
            self.last_user_chat_ts = time.time()
            entry = self.append_history("user", text, msg_id=msg_id)
            await self.broadcast({"type": "chat_ack", "entry": entry})
            ok, detail = await self.notify_albedo(
                content=text,
                kind="message",
                is_master=True,
                actor_name=actor_name,
            )
            if not ok:
                log.warning("failed to forward desktop chat to Albedo webhook: %s", detail)
                await ws.send_json({
                    "type": "system_notice",
                    "text": f"{self.pet_name}暂时没收到消息（Webhook 转发失败：{detail}）",
                    "ts": int(time.time() * 1000),
                })
            return

        if mtype == "user_interact":
            action = str(msg.get("action") or "").strip()
            notify_ai = bool(msg.get("notify_ai", True))
            if not action or not notify_ai or self.dnd:
                return
            now = time.time()
            if now - self.last_interact_notify_ts < self.interact_cooldown_sec:
                return
            self.last_interact_notify_ts = now
            actor = self.owner_name
            desc_map = {
                "pet_head": f"{actor}在桌宠上轻轻摸了摸你的头。",
                "poke_ear_L": f"{actor}在桌宠上戳了戳你的左耳，耳朵 Q 弹地抖了一下。",
                "poke_ear_R": f"{actor}在桌宠上戳了戳你的右耳，耳朵 Q 弹地抖了一下。",
                "poke_both_ears": f"{actor}在桌宠上捏了捏你的耳朵。",
            }
            content = desc_map.get(action, f"{actor}在桌宠上和你互动了（{action}）。")
            await self.notify_albedo(
                content=content,
                kind="poke",
                is_master=True,
                actor_name=actor,
            )

    def _merge_state(self, patch: dict[str, Any]) -> None:
        for k in ("preset", "hair", "outfit", "acc", "ears", "tail", "mood", "cam"):
            if k in patch:
                self.state[k] = patch[k]

    async def notify_albedo(
        self,
        *,
        content: str,
        kind: str = "message",
        is_master: bool = True,
        actor_name: str | None = None,
    ) -> tuple[bool, str]:
        if not self.webhook_url:
            return False, "webhook url empty"
        payload = {
            "source": "pet",
            "channel": "pet:desktop",
            "kind": kind,
            "is_master": is_master,
            "actor_id": "master",
            "actor_name": actor_name or self.owner_name,
            "addressed": True,
            "content": content,
        }
        return await asyncio.to_thread(_post_webhook_sync, self.webhook_url, self.webhook_secret, payload)

    async def call_tool(
        self,
        name: str,
        args: dict[str, Any],
        *,
        is_master: bool,
        channel: str,
    ) -> dict[str, Any]:
        if not caller_has_pet_access(is_master, channel):
            return {
                "isError": True,
                "content": [{"type": "text", "text": "权限不足：只有主人本人或自主思考时才能操控桌面宠物。"}],
            }

        if name == "pet_status":
            limit = int(args.get("history_limit", 6) or 0)
            limit = max(0, min(20, limit))
            recent = list(self.history)[-limit:] if limit > 0 else []
            summary = {
                "online": self.online,
                "connected_clients": len(self._clients),
                "character": dict(self.character),
                "dnd": self.dnd,
                "state": dict(self.state),
                "last_seen_ago_sec": round(time.time() - self.last_seen_ts, 1) if self.last_seen_ts else None,
                "recent_history": recent,
            }
            return {"content": [{"type": "text", "text": json.dumps(summary, ensure_ascii=False)}]}

        if not self.online:
            return {
                "isError": True,
                "content": [{
                    "type": "text",
                    "text": "本机桌面宠物当前离线（本地 albedo-pet 客户端未连接到服务器）。",
                }],
            }

        if name == "pet_say":
            text = str(args.get("text") or "").strip()
            if not text:
                return {"isError": True, "content": [{"type": "text", "text": "text 不能为空。"}]}
            proactive = bool(args.get("proactive", False))
            if proactive and self.dnd:
                return {
                    "isError": True,
                    "content": [{"type": "text", "text": "桌面宠物当前开启了「勿扰模式」，本次主动搭话已静默跳过。"}],
                }
            mood = args.get("mood")
            if mood is not None:
                mood = str(mood).strip()
                if not mood or len(mood) > 40:
                    return {"isError": True, "content": [{"type": "text", "text": f"无效 mood: {mood}"}]}
                self.state["mood"] = mood
            ear_bounce = bool(args.get("ear_bounce", True))
            jelly_blink = bool(args.get("jelly_blink", False))
            sparkle = bool(args.get("sparkle", False))
            duration_sec = args.get("duration_sec")
            dur = float(duration_sec) if duration_sec is not None else estimate_duration_sec(text)
            dur = max(3.0, min(60.0, dur))

            entry = self.append_history("assistant", text, mood=mood or self.state.get("mood"))
            payload = {
                "type": "say",
                "id": entry["id"],
                "text": text,
                "mood": mood,
                "ear_bounce": ear_bounce,
                "jelly_blink": jelly_blink,
                "sparkle": sparkle,
                "duration_sec": dur,
                "proactive": proactive,
                "ts": entry["ts"],
            }
            delivered = await self.broadcast(payload)
            return {
                "content": [{
                    "type": "text",
                    "text": f"已在桌面展示「{self.pet_name}」气泡（送达 {delivered} 个终端，表情={mood or '保持当前'}，停留 {dur:.1f}s）。",
                }]
            }

        if name == "pet_emote":
            mood = args.get("mood")
            if mood is not None:
                mood = str(mood).strip()
                if not mood or len(mood) > 40:
                    return {"isError": True, "content": [{"type": "text", "text": f"无效 mood: {mood}"}]}
                self.state["mood"] = mood
            payload = {
                "type": "emote",
                "mood": mood,
                "ear_bounce": bool(args.get("ear_bounce", False)),
                "jelly_blink": bool(args.get("jelly_blink", False)),
                "sparkle": bool(args.get("sparkle", False)),
                "ts": int(time.time() * 1000),
            }
            delivered = await self.broadcast(payload)
            return {
                "content": [{"type": "text", "text": f"已触发桌面表情动作（送达 {delivered} 个终端）。"}]
            }

        if name == "pet_dress":
            patch: dict[str, Any] = {}
            preset = args.get("preset")
            if preset is not None:
                preset = str(preset).strip()
                if not preset or len(preset) > 64:
                    return {"isError": True, "content": [{"type": "text", "text": f"无效 preset: {preset}"}]}
                advertised = self.character.get("presets") or []
                if advertised:
                    ids = [str(p.get("id")) for p in advertised if isinstance(p, dict) and p.get("id")]
                    if ids and preset not in ids:
                        return {
                            "isError": True,
                            "content": [{"type": "text", "text": f"无效 preset: {preset}（当前角色支持：{', '.join(ids)}）"}],
                        }
                patch.update({"preset": preset, "hair": preset, "outfit": preset, "acc": True, "ears": True, "tail": True})
            if args.get("hair") is not None:
                h = str(args["hair"]).strip()
                if not h or len(h) > 64:
                    return {"isError": True, "content": [{"type": "text", "text": f"无效 hair: {h}"}]}
                patch["hair"] = h
            if args.get("outfit") is not None:
                o = str(args["outfit"]).strip()
                if not o or len(o) > 64:
                    return {"isError": True, "content": [{"type": "text", "text": f"无效 outfit: {o}"}]}
                patch["outfit"] = o
            for bk in ("acc", "ears", "tail"):
                if bk in args and args[bk] is not None:
                    patch[bk] = bool(args[bk])
            if args.get("cam") is not None:
                c = str(args["cam"]).strip()
                if c not in VALID_CAMS:
                    return {"isError": True, "content": [{"type": "text", "text": f"无效 cam: {c}"}]}
                patch["cam"] = c
            if not patch:
                return {"isError": True, "content": [{"type": "text", "text": "未指定任何换装参数。"}]}
            self._merge_state(patch)
            delivered = await self.broadcast({"type": "dress", "state": patch, "ts": int(time.time() * 1000)})
            return {
                "content": [{"type": "text", "text": f"已为「{self.pet_name}」换装 {json.dumps(patch, ensure_ascii=False)}（送达 {delivered} 个终端）。"}]
            }

        return {"isError": True, "content": [{"type": "text", "text": f"未知工具: {name}"}]}


hub = PetBridgeHub(data_dir=DATA_DIR)


def _check_token(auth_header: str, query_token: str, expected: str) -> bool:
    if not expected:
        return True
    if auth_header:
        if hmac.compare_digest(auth_header, f"Bearer {expected}"):
            return True
    if query_token and hmac.compare_digest(query_token, expected):
        return True
    return False


async def handle_mcp(request: Request) -> JSONResponse:
    if not _check_token(request.headers.get("authorization") or "", "", MCP_TOKEN):
        return JSONResponse(
            {"jsonrpc": "2.0", "id": None, "error": {"code": -32001, "message": "unauthorized"}},
            status_code=401,
        )
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "invalid json"}},
            status_code=400,
        )

    req_id = body.get("id")
    method = str(body.get("method") or "")
    params = body.get("params") or {}

    if method == "notifications/initialized":
        return JSONResponse({}, status_code=202)

    if method == "initialize":
        return JSONResponse({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "albedo-pet-mcp", "version": "0.1.0"},
            },
        })

    if method == "tools/list":
        return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})

    if method == "tools/call":
        name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        is_master = (request.headers.get("x-albedo-master") or "").strip().lower() in ("1", "true", "yes")
        channel = (request.headers.get("x-albedo-channel") or "").strip()
        trace_id = (request.headers.get("x-albedo-trace-id") or "").strip()
        t0 = time.monotonic()
        try:
            result = await hub.call_tool(name, args, is_master=is_master, channel=channel)
            is_err = bool(isinstance(result, dict) and result.get("isError"))
            log.info(
                "audit mcp_tool tool=%s trace_id=%s channel=%s master=%s status=%s elapsed_ms=%d",
                name, trace_id, channel, is_master, "error" if is_err else "ok", int((time.monotonic() - t0) * 1000),
            )
            return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": result})
        except Exception as exc:
            log.warning(
                "audit mcp_tool tool=%s trace_id=%s channel=%s master=%s status=error elapsed_ms=%d err=%s",
                name, trace_id, channel, is_master, int((time.monotonic() - t0) * 1000), exc,
            )
            return JSONResponse({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": f"桌宠操作失败: {exc}"}],
                },
            })

    return JSONResponse(
        {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"method not found: {method}"}}
    )


async def handle_ws_pet(websocket: WebSocket) -> None:
    auth = websocket.headers.get("authorization") or ""
    qtok = websocket.query_params.get("token") or ""
    if not _check_token(auth, qtok, CLIENT_TOKEN):
        await websocket.close(code=4401, reason="unauthorized")
        return

    await websocket.accept()
    await hub.register_client(websocket)
    log.info("desktop pet connected (total=%d)", len(hub._clients))
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if isinstance(msg, dict):
                await hub.handle_client_message(websocket, msg)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.warning("desktop pet ws error: %s", exc)
    finally:
        hub.unregister_client(websocket)
        log.info("desktop pet disconnected (total=%d)", len(hub._clients))


async def handle_health(_request: Request) -> JSONResponse:
    return JSONResponse({
        "ok": True,
        "service": "albedo-pet-mcp",
        "online": hub.online,
        "connected_clients": len(hub._clients),
        "dnd": hub.dnd,
    })


@contextlib.asynccontextmanager
async def lifespan(_app: Starlette):
    yield


app = Starlette(
    routes=[
        Route("/mcp", handle_mcp, methods=["POST"]),
        Route("/health", handle_health, methods=["GET"]),
        WebSocketRoute("/ws/pet", handle_ws_pet),
    ],
    lifespan=lifespan,
)


if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")
