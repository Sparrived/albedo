# Albedo 部署与运维指南

本文档涵盖 **Albedo** 主程序及其配套 MCP Sidecar（`browser-mcp`、`phone-mcp`、`gacha-mcp`、`hermes-mcp`、`arxiv-research`）的从零部署、配置说明、升级流程、数据迁移与故障排查。

---

## 1. 系统架构与端口规划

Albedo 主进程与各能力侧车采用 **本机回环（`127.0.0.1`）+ Streamable HTTP MCP + Bearer 鉴权** 解耦部署，容器默认使用 `network_mode: host` 以便与宿主机上的 NapCat、Hermes 及局域网设备通信。

```mermaid
flowchart LR
    QQ["QQ / NapCat (OneBot v11 :3001)"] <--> Core["albedo 主进程 (Go)"]
    AMKR["AMKR 模型网关 (HTTPS)"] <--> Core
    Core -- "MCP :8931" --> Browser["albedo-browser (Playwright)"]
    Core -- "MCP :8933" --> Phone["albedo-phone (ADB/u2/scrcpy)"]
    Core -- "MCP + /slash :8935" --> Gacha["albedo-gacha (群友图鉴)"]
    Core -- "MCP :8932" --> Hermes["hermes-mcp (宿主机常驻)"]
    Core -- "MCP :8934" --> Arxiv["arxiv-research-mcp"]
    Gacha -- "Webhook :8930/event" --> Core
    Hermes -- "Webhook :8930/event" --> Core
```

### 服务与端口一览

| 组件 | 运行形态 | 监听地址 | 是否必选 | 作用 |
| :--- | :--- | :--- | :---: | :--- |
| `albedo` | Docker 容器 / 二进制 | `127.0.0.1:8930` (Webhook) | **必选** | 核心事件循环、记忆/SQLite、注意力门控、工具编排 |
| NapCat | 宿主机 / 容器 | `ws://127.0.0.1:3001` | **必选**（QQ 模式） | OneBot v11 WebSocket 协议接入 QQ |
| AMKR | 远程 / 本机 | `https://<amkr-host>` | **必选** | 统一多模型路由、Key 池与任务级模型绑定 |
| `albedo-browser` | Docker 容器 | `127.0.0.1:8931/mcp` | 可选 | Playwright 持久化浏览器（浏览网页、截图、交互） |
| `hermes-mcp` | 宿主机 `systemd` | `127.0.0.1:8932/mcp` | 可选 | 宿主机运维代理桥接（零第三方依赖） |
| `albedo-phone` | Docker 容器 | `127.0.0.1:8933/mcp` | 可选 | ADB Wi-Fi / uiautomator2 / scrcpy 操控安卓手机 |
| `arxiv-research` | 独立 Docker 容器 | `127.0.0.1:8934/mcp` | 可选 | arXiv 论文精读、引文追踪与 GitHub 仓库探测 |
| `albedo-gacha` | Docker 容器 | `127.0.0.1:8935` (`/mcp`, `/slash`) | 可选 | 群友图鉴抽卡/升星/羁绊 + 零 LLM `/slash` 出图 |
| `albedo-pet` | Docker 容器 | `127.0.0.1:8939` (`/mcp`, `/ws/pet`) | 可选 | 轻量 Rust 桌面宠物双向桥接（气泡聊天、主动搭话、表情/换装） |

> 所有侧车仅监听 `127.0.0.1`，**切勿将 8930~8939 端口直接暴露到公网**（`albedo-pet` 仅需通过反向代理安全暴露 `/ws/pet` 并开启 Bearer Token 鉴权）。

---

## 2. 环境与前置条件

- **操作系统**：Linux x86_64（推荐 Debian / Ubuntu / Rocky Linux）
- **容器运行时**：Docker Engine 24+ 与 Docker Compose v2（`docker compose`）
- **编译环境（如从源码编译）**：Go 1.24+（零 CGO 静态编译）
- **基础镜像说明**：
  - 通用独立部署：使用仓库根目录的 [Dockerfile](../Dockerfile)（多阶段 Go 编译 + `python:3.12-slim` 运行时），无需外部基础镜像。
  - 快速部署 / 全家桶 Sidecar（`Dockerfile.deploy`、`Dockerfile.browser`、`Dockerfile.phone`、`Dockerfile.gacha`）：默认复用包含 Playwright、Pillow、Starlette、Uvicorn 与中文字体的 Python 基础镜像（`BASE_IMAGE=sirius-pulse:latest`，可按需通过 `--build-arg BASE_IMAGE=...` 替换）。
- **外部依赖**：
  - 已就绪的 **AMKR** 工作空间（获取推理 Key，建议同时准备面板管理 Key 以便启动自动创建 Task 槽位）。
  - 已登录并开启 OneBot v11 正向 WebSocket 的 **NapCat**。

---

## 3. 目录结构规划

建议部署在 `/root/albedo`（或任意持久化目录），数据全部集中在 `./data/` 下：

```text
/root/albedo/
├── .env                          # 密钥与环境变量（chmod 600，切勿提交到 Git）
├── docker-compose.yml
├── bin/
│   └── albedo-linux-amd64        # 使用 Dockerfile.deploy 时的预编译二进制
├── mcp/
│   ├── browser_mcp.py
│   ├── phone_mcp.py
│   ├── hermes_mcp.py
│   └── gacha/
│       └── assets/               # 字体文件（如 ZCOOLKuaiLe-Regular.ttf / LXGWWenKai-Medium.ttf）
└── data/
    ├── browser_profile/          # Playwright 持久化登录态
    ├── adb_keys/                 # Android ADB 无线调试配对密钥
    ├── gacha/                    # 群友图鉴数据（gacha.db / art / avatars / quotas.json）
    └── yuebai/                   # 人格独立数据目录
        ├── config.yaml           # 主配置文件
        ├── SOUL.md               # 人格设定（热加载，修改即生效）
        ├── MEMORY.md             # 长期核心记忆（热加载）
        ├── state.db              # SQLite 状态库（历史 FTS5 / 唤醒 / 后台任务 / 订阅）
        ├── meme.db               # 群聊黑话与表达库（自动创建）
        ├── sticker_captions.json # 表情包 SHA-256 视觉描述缓存
        ├── media_cache/          # 群聊图片/表情本地缓存（自动限额 500MB / 7天清理）
        ├── memory/
        │   ├── ongoing.md
        │   ├── subscriptions.yaml # RSS/Atom 订阅列表
        │   └── people/
        ├── skills/               # 伙伴自建技能/笔记
        ├── assets/
        │   ├── portraits/        # 人物立绘参考库（按人物名建子目录）
        │   └── stickers/         # 伙伴可用表情包
        └── home/                 # 伙伴的 $HOME 工作目录（脚本 / generated / gacha_renders 等）
```

---

## 4. 环境变量配置（`.env`）

在部署根目录创建 `.env`，并**务必限制文件权限**：

```bash
touch .env && chmod 600 .env
```

模板如下（按实际启用的 Sidecar 填写，留空项不启用）：

```dotenv
# === 必选：AMKR 模型网关 ===
ALBEDO_AMKR_BASE_URL=https://amkr.example.com
ALBEDO_AMKR_API_KEY=your_amkr_inference_key
# 可选：AMKR 工作空间面板 Key，用于启动时自动创建缺失的 Task（只增不改，不覆盖已有绑定）
ALBEDO_AMKR_ADMIN_KEY=your_amkr_admin_key

# === 必选（QQ 模式）：NapCat OneBot v11 ===
ALBEDO_NAPCAT_WS_URL=ws://127.0.0.1:3001
ALBEDO_NAPCAT_TOKEN=your_napcat_ws_token
ALBEDO_QQ_SELF_ID=1234567890
ALBEDO_QQ_MASTER_ID=9876543210

# === 可选：联网搜索（不填则自动降级 DuckDuckGo HTML） ===
ALBEDO_TAVILY_API_KEY=tvly-xxxxxxxx

# === 可选：Webhook 与各 MCP Sidecar 鉴权令牌（建议用 openssl rand -hex 24 生成） ===
ALBEDO_WEBHOOK_SECRET=replace_with_random_hex
ALBEDO_HERMES_MCP_TOKEN=replace_with_random_hex
ALBEDO_PHONE_MCP_TOKEN=replace_with_random_hex
ALBEDO_GACHA_MCP_TOKEN=replace_with_random_hex
ALBEDO_PET_MCP_TOKEN=replace_with_random_hex
# 可选：若希望给本机 Rust 桌宠单独配 Token，可填下方；留空则复用 ALBEDO_PET_MCP_TOKEN
ALBEDO_PET_CLIENT_TOKEN=replace_with_random_hex

# === 可选：phone-mcp 专属安卓手机配置 ===
ALBEDO_PHONE_ADB_TARGET=192.168.x.x:5555
```

---

## 5. 主配置文件（`data/yuebai/config.yaml`）

支持 `${ENV_VAR}` 环境变量展开，敏感凭据不要写死在 YAML 中：

```yaml
name: "月白"
aliases: ["月宝", "Sirius"]
data_dir: "."
home_dir: "./home"
timezone: "Asia/Shanghai"

llm:
  base_url: "${ALBEDO_AMKR_BASE_URL}"
  api_key: "${ALBEDO_AMKR_API_KEY}"
  admin_api_key: "${ALBEDO_AMKR_ADMIN_KEY}"
  workspace: "sirius-pulse/sirius"
  chat_task: "response_generate"   # 主对话与人格输出（建议高质量主模型）
  worker_task: "task_worker"       # spawn_task 后台分身（建议高速强工具调用模型；未绑自动回退 chat_task）
  glance_task: "group_glance"      # 群聊潜水余光过滤（建议极速便宜小模型）
  meme_task: "meme_learn"          # 后台群梗/黑话学习（可选，未绑回退 glance_task -> chat_task）
  caption_task: "image_caption"    # 表情包一次性视觉打标（建议轻量多模态模型；未绑暂停 30m，不拖慢主循环）
  image_task: "image_generate"     # 生图任务（走 /v1/images/generations 与 /edits）
  chunk_timeout_seconds: 60
  image_timeout_seconds: 120
  max_retries: 2

loop:
  group_debounce_ms: 3500
  private_debounce_ms: 1200
  history_messages: 30
  max_memory_chars: 12000
  active_window_seconds: 45
  glance_min_messages: 5
  glance_cooldown_seconds: 180
  idle_wander_hours: 3
  consolidate_hour: 3

guard:
  max_tool_steps: 25
  max_daily_wakes: 36
  group_proactive_per_hour: 4
  group_proactive_min_gap_seconds: 300
  group_hush_minutes: 120
  max_unaddressed_replies: 1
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
  known_bot_ids: []                # 群里其他 Bot 的 QQ 号（防止无限互刷）
  allowed_groups: ["100000000"]    # 允许交互的 QQ 群号白名单
  allowed_private: ["9876543210"]  # 允许私聊的 QQ 号白名单
  allow_all_private: false
  command_prefixes: ["/抽卡", "/次数", "/卡组", "/图鉴", "/卡", "/送卡", "/交换", "/换卡", "/同意交换", "/拒绝交换", "/升星", "/觉醒", "/我的卡", "/羁绊", "/重铸"]

# 渐进式工具披露：MCP 默认 eager=false（懒加载，不占日常 Prompt Token），
# 需要常驻的 MCP 可显式设置 eager: true
mcp:
  - name: arxiv-research
    url: http://127.0.0.1:8934/mcp
    allow:
      - arxiv_search
      - arxiv_get_papers
      - arxiv_find_followups
      - paper_inspect_structure
      - paper_read_section
      - paper_extract_citations
      - github_probe_repo
  - name: "browser"
    url: "http://127.0.0.1:8931/mcp"
  - name: "hermes"
    url: "http://127.0.0.1:8932/mcp"
    headers:
      Authorization: "Bearer ${ALBEDO_HERMES_MCP_TOKEN}"
  - name: "gacha"
    url: "http://127.0.0.1:8935/mcp"
    slash_url: "http://127.0.0.1:8935/slash"
    slash_prefixes: ["/抽卡", "/次数", "/抽卡次数", "/我的次数", "/卡组", "/图鉴", "/卡", "/送卡", "/交换", "/换卡", "/同意交换", "/拒绝交换", "/升星", "/觉醒", "/我的卡", "/羁绊", "/重铸"]
    headers:
      Authorization: "Bearer ${ALBEDO_GACHA_MCP_TOKEN}"
  # 注：civ（白银纪元）已归档至 archive/civ/（docker-compose profiles: ["archived"]），如需恢复见 archive/civ/README.md
  - name: "phone"
    url: "http://127.0.0.1:8933/mcp"
    headers:
      Authorization: "Bearer ${ALBEDO_PHONE_MCP_TOKEN}"
  - name: "pet"
    url: "http://127.0.0.1:8939/mcp"
    headers:
      Authorization: "Bearer ${ALBEDO_PET_MCP_TOKEN}"

sensors:
  webhook_listen: "127.0.0.1:8930"
  webhook_secret: "${ALBEDO_WEBHOOK_SECRET}"
  feed_poll_minutes: 120
  tavily_api_key: "${ALBEDO_TAVILY_API_KEY}"
  search_endpoint: ""
  polls: []

# 可选：被动记忆（events / meme_* / wakes / jobs / feed_items / kv / sticker_captions / audit_*）存储后端
# 主动记忆（SOUL.md / MEMORY.md / memory/* / skills/*）始终保留本地 Markdown。
# 渐进迁移顺序：sqlite -> dual(read_backend: sqlite) -> dual(read_backend: postgres) -> postgres
storage:
  backend: "sqlite"            # sqlite（默认）| dual | postgres
  read_backend: "sqlite"       # dual 模式生效：sqlite | postgres
  postgres:
    dsn: "${ALBEDO_PG_DSN}"    # 通过独立 pg.env（0600）注入，勿写入共享 .env
    max_conns: 6
    connect_timeout_seconds: 5
    query_timeout_seconds: 5

# 可选：全链路可追溯与工具调用审计（默认开启，随 storage 写入 SQLite / PG / dual，自动脱敏密钥与按天清理）
audit:
  enabled: true
  retention_days: 90           # 自动清理超过 N 天的审计记录；0 表示永久保留
  max_arg_bytes: 16384         # 单次工具入参最大落盘字节数
  max_output_bytes: 16384      # 单次工具输出最大落盘字节数
  max_detail_bytes: 8192       # 单条系统审计详情最大落盘字节数
```

### AMKR 任务绑定建议

首次启动 `albedo` 后，若配置了 `admin_api_key`，日志会输出 `amkr tasks synced`，自动在 AMKR 面板创建上述 6 个 Task 槽位。建议在 AMKR 面板按角色分别绑定模型：

| AMKR Task | 推荐模型类型 | 说明 |
| :--- | :--- | :--- |
| `response_generate` | 高情商/强推理旗舰模型 | 决定对话质感、人设与核心规划 |
| `task_worker` | 高速强工具调用模型（如 Flash / DeepSeek / 中档思考） | 后台 `spawn_task` 多步调研提速 3~4 倍 |
| `group_glance` | 极速便宜文本模型 | 群聊潜水 `JOIN/SKIP` 二分类 |
| `meme_learn` | 极速便宜文本模型 | 后台提炼群梗、黑话与表达 |
| `image_caption` | 轻量多模态视觉模型 | 后台异步表情包打标（首次识别后永久缓存） |
| `image_generate` | OpenAI Images 兼容生图模型 | 支持 `size` / `quality` 透传及 400 自动回退 |

---

## 6. 部署方式

### 方式 A：标准 Docker Compose 部署（源码容器内编译）

适合首次部署或在服务器上直接从 Git 源码构建：

```bash
git clone https://github.com/Sparrived/albedo.git /root/albedo
cd /root/albedo

# 1. 准备 .env 与 data/yuebai/{config.yaml, SOUL.md, MEMORY.md}
# 2. 启动全部容器
docker compose up -d --build

# 3. 查看启动日志，确认 MCP 连接、AMKR 同步与 NapCat WS 均正常
docker compose ps
docker logs -f --tail 50 albedo
```

> 若仅需运行纯内核（不启用 `browser-mcp` / `phone-mcp` / `gacha-mcp`），可在 `config.yaml` 中删除对应 `mcp` 条目后单独启动：
> ```bash
> docker compose up -d --build --no-deps albedo
> ```

### 方式 B：交叉编译二进制快速部署（推荐用于高频迭代）

开发机交叉编译零 CGO 静态二进制，通过 [Dockerfile.deploy](../Dockerfile.deploy) 打包（省去服务器 Go 编译时间，全流程 ~10 秒）：

```bash
# 1. 本地跑测试并交叉编译 Linux amd64 静态二进制
go test ./...
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -ldflags="-s -w" -o bin/albedo-linux-amd64 ./cmd/albedo
file bin/albedo-linux-amd64  # 确认输出为 ELF 64-bit LSB executable, x86-64

# 2. 上传到服务器（服务器 docker-compose.yml 中 albedo.build.dockerfile 指向 Dockerfile.deploy）
scp -C bin/albedo-linux-amd64 root@<server>:/root/albedo/bin/albedo-linux-amd64

# 3. 仅重建并重启 albedo（不中断 sidecar 容器）
ssh root@<server> 'cd /root/albedo && docker compose build albedo && docker compose up -d --no-deps albedo && docker logs --tail 20 albedo'
```

### 方式 C：本机直接运行与 CLI 试聊

无需启动 NapCat 即可在本地终端调试人设、记忆与工具：

```bash
# 本地终端交互式试聊
go run ./cmd/albedo chat -config data/yuebai/config.yaml

# 宿主机直接运行完整服务
go run ./cmd/albedo run -config data/yuebai/config.yaml
```

---

## 7. 可选 Sidecar 专项配置

### 7.1 `browser-mcp`（Playwright 无头浏览器）
- `docker-compose.yml` 已挂载 `./data/browser_profile:/data/browser_profile` 持久化 Cookie/登录态，并配置 `shm_size: "1gb"` 防止 Chromium 崩溃。
- 空闲 900 秒（`BROWSER_IDLE_CLOSE_SECONDS`）后自动关闭浏览器实例释放内存，下次调用按需秒启。

### 7.2 `phone-mcp`（专属安卓手机）
1. **手机端准备**：开启开发者选项与 USB 调试；安装并启用 **ADBKeyboard**（用于中文输入）；通过 USB 首次执行 `adb tcpip 5555` 或开启无线调试。
2. **构建依赖**：[Dockerfile.phone](../Dockerfile.phone) 需在仓库 `third_party/scrcpy.tar.gz` 放置对应版本的 `scrcpy-linux-x86_64` 归档包（用于视频画面+同步音频录制）。
3. **密钥持久化**：`./data/adb_keys:/root/.android` 持久化 ADB 公私钥，容器重建后无需在手机上重新点“允许 USB 调试”。
4. **安全边界**：硬编码屏蔽银行、支付、验证码、系统设置等敏感包名；通知栏与文件传输仅限主人，群友只能请求浏览非敏感应用。

### 7.3 `gacha-mcp`（群友图鉴）
- 除 MCP 接口（`:8935/mcp`）外，还暴露零 LLM 快捷接口 `:8935/slash`；`/抽卡`、`/图鉴`、`/升星` 等命令在 `albedo` 入口直接异步路由到此接口，**不经过主循环与 LLM**。
- **中文字体**：建议将圆润中文字体（如 `LXGWWenKai-Medium.ttf`、`ZCOOLKuaiLe-Regular.ttf`）放入服务器 `/root/albedo/mcp/gacha/assets/`，避免卡片渲染中特殊字符或生僻字变方框。
- **后台画图回调**：SSR 觉醒卡与 UR 名场面卡绘制完成后，自动通过 `GACHA_WEBHOOK_URL=http://127.0.0.1:8930/event`（携带 `ALBEDO_WEBHOOK_SECRET`）唤醒 `albedo` 发群公告。
- **PostgreSQL 存储与 SQLite 平滑迁移**：默认使用本地 SQLite（`data/gacha/gacha.db`）；如需统一迁移至 PostgreSQL（推荐复用 `albedo` 库内独立隔离的 `gacha` schema，建角色与权限语句见 [scripts/pg/002_gacha_init.sql](../scripts/pg/002_gacha_init.sql)）：
  1. 在宿主机准备独立凭据文件 `pg-gacha.env`（`chmod 600`，勿写入共享 `.env`）：
     ```dotenv
     GACHA_DB_DSN=postgresql://albedo_gacha:PASSWORD@127.0.0.1:5432/albedo
     GACHA_PG_SCHEMA=gacha
     # 若运行角色仅授予 DML（不授予建表 DDL），可加：GACHA_DB_INIT_SCHEMA=0
     ```
  2. 先在切流前完成迁移校验（**先迁库再启动 PG 版 `gacha-mcp`**，避免空库先生成新 `deck_id` 冲突；内置 SQLite online backup API，无需停服即可预跑，正式切流前停 `albedo-gacha` 再幂等重跑一次即可保证零增量遗漏；若是从一期 V1 老库升级，可加 `--migrate-v2` 在校验通过后自动完成 S0 绝版归档、清理无人持有老卡与创建三大常驻卡组）：
     ```bash
     python3 scripts/pg/migrate_gacha_sqlite_to_pg.py \
       --gacha-db /root/albedo/data/gacha/gacha.db \
       --dsn "$GACHA_DB_DSN" \
       --schema gacha \
       --init-schema --verify --migrate-v2
     ```
  3. 确认输出 `VERIFICATION PASSED: 100% parity confirmed.` 后，在 `docker-compose.yml` 的 `gacha-mcp.env_file` 取消注释 `- pg-gacha.env` 并重建启动 `gacha-mcp`（日志将输出 `gacha store ready (backend=postgres, schema=gacha)`；本地 `data/gacha/art/`、`avatars/` 与 `render_cache/` 仍留在挂载目录）。

### 7.4 `hermes-mcp`（宿主机运维协作桥）
`mcp/hermes_mcp.py` 仅使用 Python 3 标准库，运行在宿主机（不进容器，无需给容器挂 `docker.sock`），推荐使用 `systemd` 托管：

```ini
# /etc/systemd/system/albedo-hermes-mcp.service
[Unit]
Description=Albedo Host Hermes Bridge MCP Server
After=network.target

[Service]
Type=simple
WorkingDirectory=/root/albedo
EnvironmentFile=/root/albedo/.env
Environment=HERMES_MCP_HOST=127.0.0.1
Environment=HERMES_MCP_PORT=8932
Environment=HERMES_BIN=/root/.local/bin/hermes
Environment=ALBEDO_WEBHOOK_URL=http://127.0.0.1:8930/event
ExecStart=/usr/bin/python3 /root/albedo/mcp/hermes_mcp.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

> 注意：`hermes_mcp.py` 读取 `HERMES_MCP_TOKEN`（与 `.env` 中给 `albedo` 用的 `ALBEDO_HERMES_MCP_TOKEN` 保持一致，可在 `systemd` 中加一行 `Environment=HERMES_MCP_TOKEN=...` 或在 `.env` 里同时定义）。

```bash
systemctl daemon-reload
systemctl enable --now albedo-hermes-mcp
systemctl status albedo-hermes-mcp
```

---

## 8. 从旧版 SiriusPulse 平滑迁移

如果已有旧版 SiriusPulse 人格数据，可使用内置迁移脚本：

```bash
python3 scripts/migrate_sirius.py \
  --src /root/SiriusPulse/data/personas/sirius \
  --dst /root/albedo/data/yuebai
```

- 自动迁移并提炼真实记忆到 `MEMORY.md`、`memory/people/`，迁移表情包与立绘参考库，导入近期聊天记录到 `state.db`（开启 FTS5 全文检索）。
- 如需保留旧图鉴数据，将旧目录 `plugin_data/artifacts/gacha/` 下的 `gacha.db`、`art/`、`avatars/` 拷贝至 `/root/albedo/data/gacha/` 即可无缝衔接。

---

## 9. 日常运维、备份与故障排查

### 常用运维命令

```bash
cd /root/albedo

# 查看所有容器与资源占用
docker compose ps
docker stats --no-stream albedo albedo-gacha albedo-browser albedo-phone

# 仅重启某个服务（不影响其他容器）
docker compose up -d --no-deps albedo
docker compose build gacha-mcp && docker compose up -d --no-deps gacha-mcp

# 实时查看主循环日志（含 trace_id / steps / elapsed_ms / llm_ms / tool_ms / cache_hit）
docker logs -f --tail 50 albedo

# 审计与全链路回溯（自动适配 sqlite / dual / postgres，支持 -json 输出）
docker exec albedo albedo audit stats -config /app/data/yuebai/config.yaml -since 24h
docker exec albedo albedo audit turns -config /app/data/yuebai/config.yaml -since 24h -limit 20
docker exec albedo albedo audit tools -config /app/data/yuebai/config.yaml -tool bash -limit 20 -full
docker exec albedo albedo audit events -config /app/data/yuebai/config.yaml -category guard -since 24h
docker exec albedo albedo audit trace -config /app/data/yuebai/config.yaml -id <trace_id> -full
```

- **热更新人设与记忆**：直接编辑 `data/yuebai/SOUL.md`、`data/yuebai/MEMORY.md`、`data/yuebai/memory/subscriptions.yaml`，下一轮对话自动读取，**无需重启容器**。
- **缓存自动回收**：`albedo` 启动时及每 6 小时自动清理 `media_cache/`（7 天 / 500 MB 上限）与 `home/generated/`（30 天 / 500 MB 上限），无需手动清盘。

### 数据备份建议

核心持久化资产只需定期备份以下路径（SQLite 建议用 `.backup` 或先停对应容器再拷贝）：

```bash
BACKUP_DIR="/root/backups/albedo-$(date +%Y%m%d)"
mkdir -p "$BACKUP_DIR"
sqlite3 /root/albedo/data/yuebai/state.db ".backup '$BACKUP_DIR/state.db'"
sqlite3 /root/albedo/data/gacha/gacha.db ".backup '$BACKUP_DIR/gacha.db'"
cp -a /root/albedo/data/yuebai/{config.yaml,SOUL.md,MEMORY.md,memory,skills,assets} "$BACKUP_DIR/"
```

### 常见故障速查

| 现象 | 排查方向与处理 |
| :--- | :--- |
| 日志频繁报 `HTTP 503 auth_unavailable` | AMKR 上游模型凭据池冷却或需账号验证；登录 AMKR 面板检查对应 Provider 健康度或增加备用凭据 |
| 日志报 `task ... is not configured` | AMKR 面板里该 Task 尚未绑定具体模型；到 AMKR 绑定即可（`worker_task`/`glance_task` 会自动回退 `chat_task`，`image_caption` 会自动暂停 30 分钟不阻塞主循环） |
| `napcat ws disconnected, retrying` | 检查 NapCat 进程是否在线、端口 `3001` 与 `ALBEDO_NAPCAT_TOKEN` 是否一致；偶发断连会自动指数退避重连 |
| 语音消息只显示 `[语音消息]` 占位 | 日志出现 `voice: get_record failed` 或 `voice: converted file unreadable`：NapCat 解码出的 MP3 要能被 albedo 读到，需让 `get_record` 返回的文件路径在 albedo 侧可访问（如把 NapCat 的临时目录共享挂载进 albedo 容器） |
| 手机工具报“手机暂时离线” | 确认手机 Wi-Fi 与服务器同网段、`ALBEDO_PHONE_ADB_TARGET` IP 未变；手机重启后需重新插线执行 `adb tcpip 5555` |
| 图鉴卡片部分生僻字/符号显示方框 | 确认 `mcp/gacha/assets/` 下已放置完整中文字体（如 `LXGWWenKai-Medium.ttf`）并重建 `gacha-mcp` |
| 世界订阅轮询报 `WARN world feed poll finished with errors` | 查看日志中的 `details=` 字段，排查对应订阅源是否失效（HTML 重定向）或触发限流（HTTP 429），编辑 `data/yuebai/memory/subscriptions.yaml` 替换即可 |
| 群里回复或后台任务偏慢 | 检查 `turn finished` 日志的 `llm_ms` vs `tool_ms`：若 `llm_ms` 占大头，可在 AMKR 下调 `response_generate` 思考档位，并给 `task_worker` 绑定更快的工具调用模型 |
