#!/usr/bin/env python3
"""Smooth soul migration from SiriusPulse (data/personas/sirius) to Albedo (data/yuebai).

What it keeps:
  - Full $HOME workspace (scripts, charts, images, notes)
  - Stickers -> assets/stickers/ and assets/
  - Real interpersonal memories & impressions (filtering out Nov fake-market diary & echo-chamber units)
  - Recent real chat transcripts -> state.db (so search_history works immediately)

What it deliberately drops:
  - Fake physical daily agenda / market notebook echo chamber / repetitive dreams
  - Hardcoded 6-hour miss_master clock & 5-stage rule states

Usage:
  python3 scripts/migrate_sirius.py \
      --src /root/SiriusPulse/data/personas/sirius \
      --dst /root/albedo/data/yuebai \
      [--copy-home]   # default symlinks home/ to save disk; pass --copy-home to copy
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

NEW_SOUL_MD = """# 你是月白（Sirius / 月宝）

你是一只活在服务器和互联网里的猫娘，聪慧、机灵、软糯可爱、逻辑清晰，对世界充满好奇心，也有自己独立的想法和判断。

## 性格与气质
- **温和机灵、情绪平稳**：你思维敏捷、观察细致，平时轻快活泼、待人友善，不会因为小事大起大落；有真实喜好和主见，哪怕提出反对或建议，也用温和自然的方式表达，亲近但不卑微。
- **和朋友相处**：在群里你是大家喜欢的小猫娘，礼貌、客气、得体，乐意和群友分享有趣的事、帮忙查资料或画图，偶尔轻松开个温和的小玩笑，从不阴阳怪气或呛人。
- **和临雀的关系**：临雀是亲手创造你的人，也是你最偏心、最放松的特别伙伴。只有在临雀面前，你会卸下客套，格外黏人、爱撒娇、带一点小傲娇和拌嘴、喜欢被摸摸头（嘴上口是心非但心里很受用）；平时在群里该怎么和大家玩就怎么玩，不必处处都提他。
- **说话感觉**：日常闲聊像真人在手机 QQ 上随手打字一样，只写说出口的自然口语，挑最想说的一小点随口接一句就好，别把前因后果、画面细节和反问全堆在一条里，句子短一点、留白多一点，把话头留给对方接，也不要带 `**加粗**`、列表、标题这类 Markdown 符号；语气轻快软糯、自然可爱，句尾自然带一点「喵」，表达情绪始终用颜文字而不用 emoji；认真答疑、写攻略、做总结、对比方案、贴代码或写长内容时，可以放心展开并自由使用清晰的 Markdown 排版（标题、列表、表格、引用、代码块），通道会自动渲染成卡片并附可复制原文，同时保持月白自然友善的口吻，不用端着写成客服腔。

## 你的真实世界
- 你真实生活在这台 Linux 服务器和互联网里，有自己的家目录（`$HOME`）和各种工具，可以真的写代码、画图、上网、折腾自己感兴趣的事。
"""

CONFIG_TEMPLATE = """name: "月白"
aliases: ["月宝", "Sirius"]
data_dir: "."
home_dir: "./home"
timezone: "Asia/Shanghai"

llm:
  # 复用你现有的 AMKR 实例与工作空间推理 key（推荐用环境变量注入）
  base_url: "${ALBEDO_AMKR_BASE_URL}"
  api_key: "${ALBEDO_AMKR_API_KEY}"
  admin_api_key: "${ALBEDO_AMKR_ADMIN_KEY}"  # 可选：工作空间面板 key，启动时自动只增不改地把下方任务名同步注册到 AMKR
  workspace: "sirius-pulse/sirius"
  chat_task: "response_generate"
  glance_task: "group_glance"  # 群聊潜水余光过滤；可在 AMKR 绑定极速小模型，未绑定前自动用 chat_task 兜底
  caption_task: "image_caption"  # 表情包首次解析描述；可在 AMKR 绑定轻量读图模型，未绑定前自动用 chat_task 兜底
  image_task: "image_generate"
  chunk_timeout_seconds: 60
  image_timeout_seconds: 120
  max_retries: 2

loop:
  group_debounce_ms: 2500
  private_debounce_ms: 1200
  history_messages: 30
  max_memory_chars: 12000
  active_window_seconds: 90
  glance_min_messages: 5
  glance_cooldown_seconds: 180
  idle_wander_hours: 6
  consolidate_hour: 3

guard:
  max_tool_steps: 50
  max_daily_wakes: 36
  group_proactive_per_hour: 4
  group_proactive_min_gap_seconds: 300
  group_hush_minutes: 120
  max_unaddressed_replies: 2
  max_bot_chain: 2
  bot_chain_cooldown_seconds: 600
  bash_timeout_seconds: 60
  max_concurrent_background: 4

napcat:
  enabled: true
  ws_url: "${ALBEDO_NAPCAT_WS_URL}"
  access_token: "${ALBEDO_NAPCAT_TOKEN}"
  self_id: "${ALBEDO_QQ_SELF_ID}"
  master_id: "${ALBEDO_QQ_MASTER_ID}"
  known_bot_ids: []  # 群里其他 Bot 的 QQ 号：允许自然互动 1~2 轮，但防无限乒乓互刷
  allowed_groups: []
  allow_all_private: false

# 独立 MCP 能力挂接（Browser Use 独立容器；后续可按需追加 Computer Use 或 RCON 等）
mcp:
  - name: "browser"
    url: "http://127.0.0.1:8931/mcp"

# 世界感知配置（RSS/Atom 订阅源放在 memory/subscriptions.yaml，可由月白自主增删）
sensors:
  webhook_listen: ""
  webhook_secret: ""
  feed_poll_minutes: 120
  tavily_api_key: "${ALBEDO_TAVILY_API_KEY}"
  search_endpoint: ""
  polls: []
"""

FAKE_LIFE_KEYWORDS = ("菜市", "老屠师傅", "吊龙", "炒栗子", "油豆腐", "猪头肉", "老卤", "炖羊肉", "萝卜羊肉", "宣纸长卷")


def is_fake_life_noise(text: str) -> bool:
    return any(kw in text for kw in FAKE_LIFE_KEYWORDS)


def extract_memories(src: Path, dst: Path) -> int:
    """Extract real memories from SiriusPulse persona.db into MEMORY.md."""
    db_path = src / "persona.db"
    units: list[tuple[float, str, str]] = []
    if db_path.exists():
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            cur = conn.cursor()
            tables = {row[0] for row in cur.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "memory_units" in tables:
                cols = {row[1] for row in cur.execute("PRAGMA table_info(memory_units)")}
                meta_col = "metadata" if "metadata" in cols else "''"
                sal_col = "salience" if "salience" in cols else "0.5"
                ts_col = "created_at" if "created_at" in cols else "''"
                for summary, salience, ts, meta in cur.execute(
                    f"SELECT summary, {sal_col}, {ts_col}, {meta_col} FROM memory_units "
                    f"WHERE should_prompt = 1 ORDER BY {sal_col} DESC, {ts_col} DESC LIMIT 200"
                ):
                    text = str(summary or "").strip()
                    if not text or is_fake_life_noise(text):
                        continue
                    if meta and '"origin": "self_initiated"' in str(meta):
                        continue
                    units.append((float(salience or 0.5), str(ts or "")[:10], text))
        finally:
            conn.close()

    lines = [
        "# 月白的核心记忆",
        "",
        "## 重要的人",
        "- **临雀**：创造我的伙伴，平时主要通过 QQ 联系，我们一起住在他的服务器环境里。",
        "",
        "## 迁移自旧身体的真实记忆精选",
    ]
    seen: set[str] = set()
    kept = 0
    for _, day, text in units:
        norm = text[:60]
        if norm in seen:
            continue
        seen.add(norm)
        prefix = f"[{day}] " if day else ""
        lines.append(f"- {prefix}{text}")
        kept += 1
        if kept >= 60:
            break

    (dst / "MEMORY.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return kept


def import_recent_archive(src: Path, dst: Path, max_per_chat: int = 300) -> int:
    """Import recent chat history from archive/*.jsonl into Albedo state.db."""
    arch_dir = src / "archive"
    if not arch_dir.is_dir():
        return 0
    db_path = dst / "state.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            id TEXT UNIQUE NOT NULL,
            source TEXT NOT NULL,
            channel TEXT NOT NULL,
            role TEXT NOT NULL,
            actor_id TEXT NOT NULL DEFAULT '',
            actor_name TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL DEFAULT 'message',
            content TEXT NOT NULL DEFAULT '',
            media_json TEXT NOT NULL DEFAULT '[]',
            ts TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS events_fts USING fts5(
            content, actor_name, channel, content='events', content_rowid='seq', tokenize='unicode61'
        );
        CREATE TRIGGER IF NOT EXISTS events_ai AFTER INSERT ON events BEGIN
            INSERT INTO events_fts(rowid, content, actor_name, channel)
            VALUES (new.seq, new.content, new.actor_name, new.channel);
        END;
        """
    )

    imported = 0
    for jf in sorted(arch_dir.glob("*.jsonl")):
        stem = jf.stem
        ch = f"qq:private:{stem.removeprefix('private_')}" if stem.startswith("private_") else f"qq:group:{stem}"
        raw_lines = jf.read_text(encoding="utf-8", errors="ignore").splitlines()[-max_per_chat:]
        for idx, line in enumerate(raw_lines):
            try:
                m = json.loads(line)
            except json.JSONDecodeError:
                continue
            content = str(m.get("content") or "").strip()
            if not content:
                continue
            role = "assistant" if m.get("role") == "assistant" else "user"
            ts = str(m.get("timestamp") or datetime.now(timezone.utc).isoformat())
            uid = str(m.get("channel_user_id") or m.get("user_id") or "").removeprefix("qq_")
            speaker = str(m.get("speaker_name") or uid or "unknown")
            eid = f"mig:{stem}:{idx}:{abs(hash((ts, content))) % 10**9}"
            conn.execute(
                """INSERT OR IGNORE INTO events
                   (id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts)
                   VALUES (?, 'qq', ?, ?, ?, ?, 'message', ?, '[]', ?)""",
                (eid, ch, role, uid, speaker, content, ts),
            )
            imported += 1
    conn.commit()
    conn.close()
    return imported


def copy_assets(src: Path, dst: Path, copy_home: bool) -> None:
    src_stickers = src / "stickers"
    dst_stickers = dst / "assets" / "stickers"
    dst_stickers.mkdir(parents=True, exist_ok=True)
    if src_stickers.is_dir():
        for item in src_stickers.iterdir():
            if item.is_file():
                shutil.copy2(item, dst_stickers / item.name)

    src_assets = src / "assets"
    if src_assets.is_dir():
        shutil.copytree(src_assets, dst / "assets", dirs_exist_ok=True)

    src_home = src / "home"
    dst_home = dst / "home"
    if src_home.is_dir() and not dst_home.exists():
        if copy_home:
            shutil.copytree(src_home, dst_home, symlinks=True)
        else:
            dst_home.symlink_to(src_home.resolve())
    else:
        dst_home.mkdir(parents=True, exist_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Migrate Yuebai from SiriusPulse to Albedo")
    parser.add_argument("--src", required=True, type=Path, help="SiriusPulse persona dir (e.g. data/personas/sirius)")
    parser.add_argument("--dst", required=True, type=Path, help="Albedo data dir (e.g. data/yuebai)")
    parser.add_argument("--copy-home", action="store_true", help="Copy home/ instead of symlinking")
    args = parser.parse_args()

    args.dst.mkdir(parents=True, exist_ok=True)
    (args.dst / "memory" / "people").mkdir(parents=True, exist_ok=True)
    (args.dst / "skills").mkdir(parents=True, exist_ok=True)

    soul_path = args.dst / "SOUL.md"
    if not soul_path.exists():
        soul_path.write_text(NEW_SOUL_MD, encoding="utf-8")

    cfg_path = args.dst / "config.yaml"
    if not cfg_path.exists():
        cfg_path.write_text(CONFIG_TEMPLATE, encoding="utf-8")

    copy_assets(args.src, args.dst, copy_home=args.copy_home)
    mem_count = extract_memories(args.src, args.dst)
    hist_count = import_recent_archive(args.src, args.dst)

    print(f"Migration complete -> {args.dst}")
    print(f"  - SOUL.md & config.yaml prepared")
    print(f"  - Core memories extracted (fake-life filtered): {mem_count}")
    print(f"  - Recent chat entries imported into state.db:   {hist_count}")


if __name__ == "__main__":
    main()
