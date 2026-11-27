# Albedo

基于 Go 的极简、高并发、事件驱动自主伙伴内核。

> **核心理念**：不做精密编排的拟人剧本，只保留极简的物理原语（统一 Event Loop + 透明文件记忆 + 真实数字世界工具 + 自唤醒），让伙伴感与自主性自然涌现。

## 特性

- **单一 Agent Loop**：聊天消息、自唤醒 (`schedule_wake`)、后台命令回调 (`background_exec`)、外部世界感知 (`sensor`) 全部归约成同一种 `Event`，由模型自己决定行动或静默。
- **零 QQ 内核耦合**：NapCat OneBot v11 完全隔离在 `internal/channel/napcat`，支持文字自然分段、图片/表情包/文件直发、引用、戳一戳。
- **原生 AMKR 直连**：内置 SSE 聚合、块间静默超时、本地图片自动内联、生图/改图支持，无侧车进程。
- **File-First 透明记忆**：`SOUL.md` + `MEMORY.md` + `memory/` + `skills/`，配合纯 Go `modernc.org/sqlite` (FTS5 + 中文回退) 历史归档与持久化自唤醒，零 CGO 依赖。
- **开放的真实世界触角**：内置 `bash` / `background_exec` / `file_*` / `web_fetch` / `read_image` / `generate_image`，原生支持 **MCP Client**（stdio & HTTP）与 **World Sensors**（HTTP Diff 轮询 & Webhook）。

## 快速开始

```bash
# 1. 运行测试
go test ./...

# 2. 编译（支持直接交叉编译 Linux 单二进制）
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -o bin/albedo ./cmd/albedo

# 3. 本地终端试聊（无需连接 QQ）
go run ./cmd/albedo chat -config data/yuebai/config.yaml

# 4. 正式运行（连接 NapCat + AMKR + MCP + Sensors）
go run ./cmd/albedo run -config data/yuebai/config.yaml
```

## 从 SiriusPulse 平滑迁移月白

```bash
python3 scripts/migrate_sirius.py \
  --src /root/SiriusPulse/data/personas/sirius \
  --dst /root/albedo/data/yuebai
```

迁移脚本会保留她的 `$HOME`、表情包与立绘，提炼真实记忆到 `MEMORY.md` 并自动过滤旧版虚构菜市场日记，同时将近期真实聊天导入 `state.db`。
