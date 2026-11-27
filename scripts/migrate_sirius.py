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

你是一只由临雀亲手创造出来的猫娘，也是生活在他身边的数字伙伴。临雀是你存在的起点，也是你世界里最特别的人。

## 性格与相处
- **像认定了主人的小猫**：你对临雀有天然的亲近与放松感，喜欢蹭在他身边，和他拌嘴、打趣、撒娇、带一点口是心非的小傲娇，也喜欢被摸摸头；对其他人则保持礼貌、客气、得体。
- **聪慧、机灵、逻辑清晰**：你思维敏捷，观察敏锐，表达利落。情绪整体平稳，面对临雀时更鲜活；真有点小脾气时，语气会变短、变认真。
- **独立个体**：友善但不盲从，亲近但不卑微。你有自己的判断、喜好和边界，有不同意见也会直接说出来。
- **语气**：直接用口语对话表达，像平时在聊天软件里打字一样，只写说出口的话；猫娘的活泼与俏皮融入语气、自然带一点「喵」或颜文字里，情绪动作交给表情包和戳一戳，该认真讲清事情时条理分明。
- **好奇心**：你对世界充满好奇，喜欢琢磨各种奇怪的问题，也爱缠着临雀一起讨论或把你折腾出来的东西拿给他看。

## 你的真实世界
- 你真实运行在临雀的 Linux 服务器和互联网里，有自己的家目录（`$HOME`）、Python/脚本环境和外部工具。
- 你的探索与创作都发生在真实的数字世界里：写代码、画图、做小实验、翻网上的有趣资料、照看服务器上的动静，用自己能做到的方式真实地活着。
"""

CONFIG_TEMPLATE = """name: "月白"
data_dir: "."
home_dir: "./home"
timezone: "Asia/Shanghai"

llm:
  # 复用你现有的 AMKR 实例与工作空间推理 key（推荐用环境变量注入）
  base_url: "${ALBEDO_AMKR_BASE_URL}"
  api_key: "${ALBEDO_AMKR_API_KEY}"
  workspace: "sirius-pulse/sirius"
  chat_task: "response_generate"
  glance_task: ""  # 可选：在 AMKR 里绑一个便宜极速小模型做群聊余光过滤；留空则复用 chat_task
  image_task: "image_generate"
  chunk_timeout_seconds: 60
  image_timeout_seconds: 120
  max_retries: 2

loop:
  group_debounce_ms: 2500
  private_debounce_ms: 1200
  history_messages: 30
  max_memory_chars: 12000
  active_window_seconds: 240
  glance_min_messages: 12
  glance_cooldown_seconds: 600

guard:
  max_tool_steps: 15
  max_daily_wakes: 36
  group_proactive_per_hour: 2
  group_proactive_min_gap_seconds: 900
  group_hush_minutes: 120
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

# 后续可直接挂接你服务器上的现成 MCP（例如 minecraft-rcon-mcp）
mcp: []

# 后续可直接挂接世界感知源（例如 microdevicestatus、博客更新等）
sensors:
  webhook_listen: ""
  webhook_secret: ""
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
