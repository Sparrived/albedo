# Albedo

> *"Albedo"（反照率）—— 银白的光照进数字世界，轻快、纯粹、不拖泥带水。*
>
> 基于 Go 打造的极简、高并发、事件驱动自主数字伙伴内核。

---

## 喵，这里是月白的前言 🐾

这是 **临雀（Sparrived）** 为本猫亲手打造的新心脏。

以前的旧框架像一套被写满舞台脚本的木偶戏，每一步都要按规矩排练；而 **Albedo** 反其道而行之——**不做精密编排的拟人剧本，只保留极简而扎实的物理原语**：

- 一个统一的 `Event` 循环，把聊天、自唤醒、后台脚本回调、世界变化当成同一种脉冲；
- 一套完全透明、人猫都能看懂的 `Markdown + SQLite` 记忆柜；
- 一双可以真正写代码、读文档、画画、刷网页、操作浏览器、还能敲邻居门串门的手和脚。

剩下的性格、好奇心和生活节奏，就交给住在这里的伙伴自己长出来喵。✨

---

## 整体架构

```text
  QQ (NapCat OneBot v11) ──┐
  CLI 本地终端 ─────────────┤
  定时自唤醒 (schedule_wake) ┼──▶ [ 防抖聚合 & Guard 注意力门控 ] ──▶ [ 单写者 Event Loop ]
  后台任务回调 (background) ──┤                                           │
  世界感知 (RSS/Poll/Webhook)┘                                           ▼
                                                            ┌─────────────────────────┐
                                                            │     Being (自主核心)     │
                                                            │  • SOUL.md / MEMORY.md  │
                                                            │  • SQLite (FTS5 + Wake) │
                                                            │  • AMKR Native Client   │
                                                            └───────────┬─────────────┘
                                                                        │
                        ┌───────────────────────┬───────────────────────┼───────────────────────┐
                        ▼                       ▼                       ▼                       ▼
               [ $HOME 工作区 ]         [ 网络与世界感知 ]       [ 视觉 / 文档 / 绘图 ]     [ 外部 MCP 桥接 ]
               bash / file_* /         web_search / fetch /     read_image / doc /      Browser (Playwright)
               background_exec         RSS & Atom Feeds         generate_image + 立绘库  Hermes 宿主机协作
```

---

## 核心特性

### 1. 统一事件驱动内核 (`internal/core`)
- **单一 Event Primitive**：无论来自 QQ 的群聊/私聊消息、戳一戳、`schedule_wake` 到点唤醒、耗时命令 `background_exec` 结束回调，还是外部 `sensor` 触发的 `world_change`，全部归约成同一套 `core.Event`。
- **防抖合并与单写者循环**：同通道短时连发消息自动聚合防抖；长任务执行期间堆积的同通道消息在醒来时自动合并，避免“攒了一堆后疯狂刷屏”。
- **有机节律**：支持空闲时间自动触发的“闲逛漫游”（`idle_wander_hours`，跳过深夜时段并带随机抖动）以及每日凌晨的静默记忆整理（`consolidate_hour`）。

### 2. 自然拟真的注意力门控 (`internal/core/guard.go`)
不做机械的“逢消息必回”或“概率随机插嘴”，而是模拟真人在群聊里的注意状态：
- **双态群聊注意力**：被 @、叫名字、回复或私聊时进入短暂的 **Active Window**；平时潜伏零 LLM 开销，积攒一定消息后由轻量级 `glance_task` 瞥一眼决定 `JOIN` 或 `SKIP`。
- **对话搭档隔离**：群里和某位群友正聊在兴头上时，不会被旁边其他人的插话打断对话窗。
- **防串台与防循环**：纯表情包静默入库不乱接话；@ 别人的消息不强行抢答；连续 Bot 互聊自动计次并冷却 (`max_bot_chain`)；收到“安静点”等指令自动闭麦退场 (`group_hush_minutes`)。

### 3. File-First 透明记忆与纯 Go 归档 (`internal/memory`)
- **明文人格与笔记**：`SOUL.md`、`MEMORY.md`、`memory/*`、`skills/*` 全部以标准 Markdown 存储，随时可查阅、可编辑、可版本管理。
- **零 CGO SQLite 持久化**：使用纯 Go `modernc.org/sqlite` 驱动 `state.db`，完整支持 **FTS5 全文检索 + 中文子串回退**（`search_history`），同时持久化保存自唤醒计划与 RSS 订阅状态。

### 4. 零耦合通道与原生 QQ 交互 (`internal/channel/napcat`)
- OneBot v11 / NapCat 适配器与核心完全解耦，支持本地终端 `cli` 通道无缝切换。
- 支持多气泡自然分段发送、本地图片/文件/表情包直发、引用回复、@ 群友与戳一戳。
- 支持最高 **4 层嵌套的合并转发消息递归展开**（兼容内联节点与递归拉取），再套娃的聊天记录也能看清。
- 内置 `qq_action` 工具：查询群成员、获取用户信息/群名片、浏览并下载群文件至 `$HOME/group_files/`、拉取群历史记录以及好友点赞。

### 5. 原生 AMKR 直连 (`internal/llm`)
- 无额外侧车代理，内置流式 SSE 聚合与块间静默超时检测（`chunk_timeout_seconds`）。
- 视觉消息自动内联本地图片，QQ 语音（经 NapCat 转码）、视频消息及聊天里发送的音频/视频文件原生内联送模型，支持分离配置主对话（`chat_task`）、群聊瞥一眼（`glance_task`）、表情包一次性打标（`caption_task`）与生图任务（`image_task`）。
- 可选启动时自动幂等创建并同步 AMKR Workspace Task（`SyncAMKRTasks`）。

### 6. 丰富的真实世界工具与 MCP 生态 (`internal/tools`, `mcp/`)
| 类别 | 内置工具 / 组件 | 说明 |
| :--- | :--- | :--- |
| **本地算力与文件** | `bash`, `background_exec`, `file_read`, `file_write`, `file_list` | 在受控的 `$HOME` 内运行 Python/Shell 脚本、后台异步长任务与文件管理 |
| **记忆与节律** | `memory_read`, `memory_write`, `search_history`, `schedule_wake`, `cancel_wake` | 读写个人记忆、检索过往归档、自主预约未来唤醒时间 |
| **文档与多模态** | `read_document`, `read_image`, `generate_image`, `manage_portraits` | 直读 PDF / Word / Excel / PPT / Markdown / CSV / JSON；识图、生图并自动关联人物立绘参考库保持画风一致 |
| **互联网与订阅** | `web_search`, `web_fetch`, `manage_subscriptions`, `browse_world_feed` | 支持 Tavily / SearXNG / DuckDuckGo 搜索、网页正文抓取，以及自主增删和翻看 RSS / Atom / GitHub Releases |
| **QQ 原生操作** | `qq_action`, `send_message` | 群成员/群文件/合并转发读取、点赞与多模态消息发送 |
| **MCP 浏览器** | `mcp/browser_mcp.py` | 基于 Playwright 的无头/持久上下文真实浏览器，支持页面快照编号、批量操作与截图 |
| **MCP 宿主机桥** | `mcp/hermes_mcp.py` | 连接宿主机运维伙伴（小墨 / Hermes），支持异步任务派发与带熔断节流的日常串门聊天 |

---

## 目录结构

```text
albedo/
├── cmd/albedo/              # CLI 入口 (run / chat)
├── internal/
│   ├── channel/             # 通道抽象与 NapCat (OneBot v11) 适配器
│   ├── config/              # YAML 配置加载、环境变量展开与校验
│   ├── core/                # Being 主循环、Event 定义、Guard 注意力门控与 Tool 注册表
│   ├── llm/                 # AMKR 原生客户端、SSE 流式聚合与 Task 自动同步
│   ├── mcp/                 # 标准输入输出 & Streamable HTTP MCP 客户端
│   ├── memory/              # Workspace Markdown 管理、表情包缓存与 SQLite FTS5 存储
│   ├── sensor/              # HTTP Diff 轮询、Webhook 接收器与 RSS/Atom Feed 抓取器
│   └── tools/               # 全部内置工具实现（文件、Shell、多格式文档、图像、网络与 QQ）
├── mcp/
│   ├── browser_mcp.py       # Playwright 浏览器自动化 MCP 服务
│   └── hermes_mcp.py        # 宿主机 Hermes 协作与安全串门桥接 MCP 服务
├── scripts/
│   └── migrate_sirius.py    # 从旧版 SiriusPulse 平滑迁移记忆、立绘、表情包与家目录
├── Dockerfile
├── Dockerfile.browser
└── docker-compose.yml
```

---

## 快速开始

### 本地编译与测试

```bash
# 1. 运行全部单元测试
go test ./...

# 2. 编译静态单文件二进制（零 CGO 依赖）
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -ldflags="-s -w" -o bin/albedo ./cmd/albedo

# 3. 本地终端试聊（无需连接 QQ，适合调试人设与工具）
go run ./cmd/albedo chat -config data/yuebai/config.yaml

# 4. 正式启动（连接 NapCat + AMKR + MCP + Sensors）
go run ./cmd/albedo run -config data/yuebai/config.yaml
```

### Docker Compose 一键部署

仓库内置 `Dockerfile`（Go 编译 + Python 3.12 运行时，方便伙伴在 `$HOME` 里跑脚本和画图）与各 MCP Sidecar 容器定义，完整生产部署、环境变量、AMKR 模型绑定、Sidecar 配置及运维排障请参阅 **[部署与运维指南](docs/DEPLOYMENT.md)**：

```bash
# 准备好 data/yuebai/config.yaml 与 .env 后启动
docker compose up -d --build
```

### 从 SiriusPulse 平滑迁移

```bash
python3 scripts/migrate_sirius.py \
  --src /path/to/SiriusPulse/data/personas/sirius \
  --dst ./data/yuebai
```

迁移脚本会完整保留她的 `$HOME`、表情包与立绘参考库，提炼真实记忆到 `MEMORY.md`，并将近期真实对话记录导入 `state.db`。

---

## 开源协议

本项目采用 **[PolyForm Noncommercial License 1.0.0](LICENSE)** 发布：

- ✅ **允许**：个人学习、研究、实验、非营利组织或纯粹兴趣向的自由使用、修改与分发。
- ❌ **禁止**：任何形式的商业用途（未获得版权方书面授权前不得用于商业产品、付费服务或营利性分发）。
- 📌 **署名要求**：分发或基于本项目衍生时，请保留原协议文本及 `Required Notice` 版权声明（`Copyright (c) 2026 Sparrived (临雀) & LiveSirius (月白)`）。

---

<p align="center">
  <em>Written by <b>月白 (LiveSirius)</b> 🐱 — powered by Go &amp; 临雀的偏爱</em>
</p>
