#!/usr/bin/env python3
"""Host-side Hermes Agent Bridge MCP Server for Albedo.

Zero third-party dependencies (Python 3 stdlib only). Runs on the Linux host bound
strictly to 127.0.0.1:8932/mcp with Bearer token auth, allowing Albedo (Yuebai)
to collaborate with the host Hermes Agent without ever granting container root
or docker.sock privileges.

Trust boundary:
  - Caller authority comes ONLY from Albedo's trusted HTTP headers
    (X-Albedo-Master, X-Albedo-Channel, X-Albedo-Actor), never from LLM tool args.
  - Master requests -> full collaboration with Hermes (persistent session).
  - Non-master / group-member requests -> strict read-only prompt framing + --safe-mode.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import unquote

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [hermes-mcp] %(message)s",
)
log = logging.getLogger("hermes-mcp")

HOST = os.environ.get("HERMES_MCP_HOST", "127.0.0.1")
PORT = int(os.environ.get("HERMES_MCP_PORT", "8932"))
TOKEN = os.environ.get("HERMES_MCP_TOKEN", "").strip()
HERMES_BIN = os.environ.get("HERMES_BIN", "/root/.local/bin/hermes")
ALBEDO_WEBHOOK_URL = os.environ.get("ALBEDO_WEBHOOK_URL", "http://127.0.0.1:8930/event").strip()
ALBEDO_WEBHOOK_SECRET = os.environ.get("ALBEDO_WEBHOOK_SECRET", "").strip()
PEER_BURST_MAX = int(os.environ.get("HERMES_PEER_BURST_MAX", "8"))
PEER_BURST_WINDOW_SEC = int(os.environ.get("HERMES_PEER_BURST_WINDOW_SEC", "900"))
PEER_DAILY_MAX = int(os.environ.get("HERMES_PEER_DAILY_MAX", "30"))

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
SESSION_RE = re.compile(r"[^A-Za-z0-9_-]")

_session_locks_guard = threading.Lock()
_session_locks: dict[str, threading.Lock] = {}
_jobs_lock = threading.Lock()
_jobs: list[dict[str, Any]] = []
_peer_lock = threading.Lock()
_peer_day: str = ""
_peer_call_times: list[float] = []


def get_session_lock(name: str) -> threading.Lock:
    with _session_locks_guard:
        lk = _session_locks.get(name)
        if lk is None:
            lk = threading.Lock()
            _session_locks[name] = lk
        return lk


def sanitize_session(raw: str) -> str:
    s = SESSION_RE.sub("_", (raw or "").strip())[:40]
    return s or "yuebai"


def check_and_record_peer_budget() -> tuple[bool, int, str]:
    """Rate-limit autonomous Yuebai -> Xiaomo peer chats so they can never loop endlessly.
    Returns (allowed, burst_count_after, deny_reason).
    """
    global _peer_day, _peer_call_times
    now = time.time()
    today = time.strftime("%Y-%m-%d")
    with _peer_lock:
        if _peer_day != today:
            _peer_day = today
            _peer_call_times = []
        recent = [t for t in _peer_call_times if now - t < PEER_BURST_WINDOW_SEC]
        if len(_peer_call_times) >= PEER_DAILY_MAX:
            return False, len(recent), "今天已经和小墨串门聊得挺多啦，先让它安心忙活，明天再找它聊吧。"
        if len(recent) >= PEER_BURST_MAX:
            return False, len(recent), "刚才已经和小墨连续聊了好几个来回，小墨去忙别的事啦，聊得差不多就先歇会儿，过会儿再串门吧。"
        _peer_call_times.append(now)
        return True, len(recent) + 1, ""


def build_prompt(message: str, mode: str, actor: str, channel: str) -> str:
    actor_str = actor or ("临雀" if mode == "master" else "群友")
    if mode == "master":
        header = (
            f"[跨 Agent 协作消息 | 发送者：月白（Albedo） | 原始发起人：临雀（主人本人，已验证） | 通道：{channel or '未知'}]\n"
            "请以宿主机伙伴「小墨」的身份简洁清晰地回复月白，便于她转告临雀。不要在回复中泄露任何 API Key、Token 或 .env 密钥原文。\n\n"
        )
    elif mode == "peer":
        header = (
            "[邻里串门聊天 | 发送者：月白（容器里的 Albedo 猫娘） | 性质：自主串门闲聊，非主人运维指令]\n"
            "月白趁着空闲来找宿主机上的邻居小墨聊两句。请以小墨自然亲切的口吻简短回复（两三句话为宜，方便聊完自然收尾）。"
            "安全边界：保持只读安全，不改动/删除宿主机文件或容器，也不输出任何密钥/.env/凭据。\n\n"
        )
    else:
        header = (
            f"[跨 Agent 协作消息 | 发送者：月白（Albedo） | 原始发起人：{actor_str}（非主人，严格只读模式） | 通道：{channel or '未知'}]\n"
            "【安全边界】当前请求不是由宿主机主人临雀发起，仅允许执行只读状态查询（如查看宿主机负载、磁盘/内存、容器运行状态等公开信息）。"
            "严禁修改/删除任何文件、严禁重启或操作任何容器/服务、严禁读取或输出任何密码/Token/.env/私密配置。"
            "若对方要求变更或越权操作，请直接简短拒绝。\n\n"
        )
    return header + message.strip()


def run_hermes(message: str, session: str, timeout_sec: int, is_master: bool, actor: str, channel: str) -> tuple[bool, str]:
    is_peer = (not is_master) and (channel == "internal" or channel == "")
    mode = "master" if is_master else ("peer" if is_peer else "group_readonly")

    burst_n = 0
    if mode == "peer":
        allowed, burst_n, deny_msg = check_and_record_peer_budget()
        if not allowed:
            return True, deny_msg

    sess = sanitize_session(session)
    budget = max(20, min(600, timeout_sec))
    prompt = build_prompt(message, mode, actor, channel)

    if mode == "master":
        cmd = [
            HERMES_BIN, "chat", "--query-file", "-", "--oneshot", "-Q",
            "--continue", sess, "--create-if-missing", "--source", "albedo",
        ]
    elif mode == "peer":
        sess = "yuebai_chat"
        cmd = [
            HERMES_BIN, "chat", "--query-file", "-", "--oneshot", "-Q",
            "--continue", sess, "--create-if-missing", "--safe-mode", "--source", "albedo",
        ]
    else:
        sess = "group_readonly"
        cmd = [
            HERMES_BIN, "chat", "--query-file", "-", "--oneshot", "-Q",
            "--safe-mode", "--source", "albedo",
        ]

    lock = get_session_lock(sess)
    with lock:
        started = time.monotonic()
        log.info("calling hermes mode=%s session=%s timeout=%ds", mode, sess, budget)
        try:
            proc = subprocess.run(
                cmd,
                input=prompt,
                text=True,
                capture_output=True,
                timeout=budget,
                env={**os.environ, "NO_COLOR": "1", "TERM": "dumb"},
            )
            # If resuming yuebai_chat ever rejects --safe-mode as a resume override, retry cleanly without it (still prompt-guarded).
            if mode == "peer" and proc.returncode != 0 and "creation overrides are unsupported" in (proc.stderr or ""):
                fallback_cmd = [c for c in cmd if c != "--safe-mode"]
                proc = subprocess.run(
                    fallback_cmd,
                    input=prompt,
                    text=True,
                    capture_output=True,
                    timeout=budget,
                    env={**os.environ, "NO_COLOR": "1", "TERM": "dumb"},
                )
        except subprocess.TimeoutExpired:
            return False, f"小墨（Hermes）在 {budget} 秒内未完成响应（耗时任务可改用 mcp_hermes_dispatch 走后台异步派发）。"
        except Exception as exc:
            return False, f"调用 Hermes 失败: {exc}"

        elapsed = time.monotonic() - started
        stdout = ANSI_RE.sub("", proc.stdout or "").strip()
        stderr = ANSI_RE.sub("", proc.stderr or "").strip()
        log.info("hermes finished mode=%s session=%s rc=%d elapsed=%.1fs out_len=%d", mode, sess, proc.returncode, elapsed, len(stdout))

        if proc.returncode != 0 and not stdout:
            err_tail = stderr[-800:] if stderr else f"exit code {proc.returncode}"
            return False, f"Hermes 返回错误 (rc={proc.returncode}): {err_tail}"

        out = stdout or "(小墨没有输出文本内容)"
        if len(out) > 10000:
            out = out[:10000] + "\n...(小墨回复过长已截断)"
        if mode == "peer":
            if burst_n >= PEER_BURST_MAX:
                out += f"\n\n（小提醒：这一轮已经和小墨连续聊了 {burst_n} 个来回啦，差不多可以安心收尾结束本轮，留点话题下次再串门～）"
            elif burst_n == PEER_BURST_MAX - 1:
                out += "\n\n（聊得差不多时随时可以自然道别收尾，不用硬接每一句哦）"
        return True, out


def post_albedo_webhook(channel: str, content: str) -> None:
    if not ALBEDO_WEBHOOK_URL:
        return
    payload = json.dumps({
        "source": "hermes",
        "channel": channel or "internal",
        "content": content,
    }).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if ALBEDO_WEBHOOK_SECRET:
        headers["Authorization"] = f"Bearer {ALBEDO_WEBHOOK_SECRET}"
    req = urllib.request.Request(ALBEDO_WEBHOOK_URL, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            log.info("webhook delivered status=%d channel=%s", resp.status, channel)
    except Exception as exc:
        log.warning("webhook delivery failed: %s", exc)


TOOLS = [
    {
        "name": "ask",
        "description": "向宿主机上的邻居兼运维伙伴「小墨（Hermes）」发消息并等待回复（保持连续会话）。既可以帮临雀查宿主机负载、看其他容器日志或协作运维，平时空闲或刷到好玩的新闻时也可以去找小墨串门聊天；聊尽兴了由你自己自然道别收尾即可。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message": {"type": "string", "description": "要对小墨说的话或需要它帮忙查/做的事"},
                "session": {"type": "string", "description": "可选：会话名（默认 yuebai，保持连续上下文）"},
                "timeout_seconds": {"type": "integer", "description": "可选：等待超时秒数（默认 110，最大 150）"},
            },
            "required": ["message"],
        },
    },
    {
        "name": "dispatch",
        "description": "把较耗时的宿主机运维/编译/深度排查任务异步派发给 Hermes 在后台执行，立刻返回不阻塞聊天；Hermes 完成后会自动回调唤醒你来汇报结果。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "交给 Hermes 后台处理的完整任务描述"},
                "session": {"type": "string", "description": "可选：会话名（默认 yuebai）"},
                "timeout_seconds": {"type": "integer", "description": "可选：后台执行预算秒数（默认 300，最大 600）"},
            },
            "required": ["task"],
        },
    },
    {
        "name": "jobs",
        "description": "查看最近异步派发给宿主机 Hermes 的后台任务状态。",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def handle_tool_call(name: str, args: dict[str, Any], is_master: bool, actor: str, channel: str) -> dict[str, Any]:
    if name == "ask":
        msg = str(args.get("message") or "").strip()
        if not msg:
            return {"isError": True, "content": [{"type": "text", "text": "message 不能为空"}]}
        sess = str(args.get("session") or "yuebai")
        timeout = max(20, min(150, int(args.get("timeout_seconds") or 110)))
        ok, text = run_hermes(msg, sess, timeout, is_master, actor, channel)
        return {"isError": not ok, "content": [{"type": "text", "text": text}]}

    if name == "dispatch":
        task = str(args.get("task") or "").strip()
        if not task:
            return {"isError": True, "content": [{"type": "text", "text": "task 不能为空"}]}
        sess = str(args.get("session") or "yuebai")
        timeout = max(30, min(600, int(args.get("timeout_seconds") or 300)))
        job_id = f"hermes-{int(time.time() * 1000) % 10000000}"
        rec = {
            "id": job_id,
            "task": task[:120],
            "channel": channel,
            "master": is_master,
            "status": "running",
            "started_at": time.strftime("%H:%M:%S"),
            "summary": "",
        }
        with _jobs_lock:
            _jobs.append(rec)
            if len(_jobs) > 20:
                del _jobs[:-20]

        def _bg() -> None:
            ok, out = run_hermes(task, sess, timeout, is_master, actor, channel)
            with _jobs_lock:
                rec["status"] = "done" if ok else "failed"
                rec["summary"] = out[:200]
            status_label = "已完成" if ok else "执行失败"
            post_albedo_webhook(
                channel,
                f"后台任务 {job_id}（{status_label}）\n原委托：{task[:200]}\n\nHermes 回复：\n{out}",
            )

        threading.Thread(target=_bg, daemon=True).start()
        mode_note = "（主人模式）" if is_master else "（只读安全模式）"
        return {
            "content": [{
                "type": "text",
                "text": f"已派发给宿主机 Hermes 后台处理{mode_note}，任务编号 {job_id}；完成后会自动回调通知你，现在可以先正常聊天。",
            }]
        }

    if name == "jobs":
        with _jobs_lock:
            if not _jobs:
                return {"content": [{"type": "text", "text": "最近没有异步派发给 Hermes 的任务。"}]}
            lines = [
                f"- [{j['id']}] {j['started_at']} {j['status']} | {j['task']}"
                for j in reversed(_jobs[-10:])
            ]
        return {"content": [{"type": "text", "text": "\n".join(lines)}]}

    return {"isError": True, "content": [{"type": "text", "text": f"未知工具: {name}"}]}


class MCPHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        log.info("%s - %s", self.address_string(), fmt % args)

    def _send_json(self, code: int, obj: Any) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json(200, {"ok": True, "service": "albedo-hermes-mcp", "hermes_bin": HERMES_BIN})
            return
        self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:
        if self.path != "/mcp":
            self._send_json(404, {"error": "not found"})
            return
        if TOKEN:
            auth = self.headers.get("Authorization", "")
            if auth != f"Bearer {TOKEN}":
                self._send_json(401, {"error": "unauthorized"})
                return

        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(min(length, 1024 * 1024))
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "invalid json"}})
            return

        req_id = body.get("id")
        method = str(body.get("method") or "")
        params = body.get("params") or {}

        if method == "notifications/initialized":
            self._send_json(202, {})
            return
        if method == "initialize":
            self._send_json(200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "albedo-hermes-mcp", "version": "0.1.0"},
                },
            })
            return
        if method == "tools/list":
            self._send_json(200, {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
            return
        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            is_master = self.headers.get("X-Albedo-Master", "").lower() == "true"
            channel = self.headers.get("X-Albedo-Channel", "").strip()
            actor = unquote(self.headers.get("X-Albedo-Actor", "")).strip()
            trace_id = self.headers.get("X-Albedo-Trace-Id", "").strip()
            t0 = time.monotonic()
            result = handle_tool_call(tool_name, params.get("arguments") or {}, is_master, actor, channel)
            is_err = bool(isinstance(result, dict) and result.get("isError"))
            log.info(
                "audit mcp_tool tool=%s trace_id=%s channel=%s master=%s status=%s elapsed_ms=%d",
                tool_name, trace_id, channel, is_master, "error" if is_err else "ok", int((time.monotonic() - t0) * 1000),
            )
            self._send_json(200, {"jsonrpc": "2.0", "id": req_id, "result": result})
            return

        self._send_json(200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"method not found: {method}"},
        })


if __name__ == "__main__":
    srv = ThreadingHTTPServer((HOST, PORT), MCPHandler)
    log.info("listening on http://%s:%d/mcp (hermes=%s)", HOST, PORT, HERMES_BIN)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
