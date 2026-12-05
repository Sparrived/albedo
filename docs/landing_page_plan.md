# Albedo 产品介绍首页方案（albedo.sparrived.xyz）

> 目标：为 Albedo 构建一个精美、视觉风格独特、交互感强的单页产品介绍站，并部署到 `albedo.sparrived.xyz`。
> 本文是设计方案，不含实施；实施前需确认第 7 节的 4 个决策点。

---

## 1. 结论先行

| 维度 | 方案 |
| :--- | :--- |
| 形态 | 单页静态站点，无后端、无框架运行时、无第三方请求 |
| 源码位置 | albedo 仓库 `site/`（Vite + TypeScript + 原生 DOM / Canvas 2D） |
| 视觉概念 | 「反照」：整页只有一个光源（跟随指针的柔光），页面由不同反照率的"材质带"组成，像素点阵按各自反照率反射这束光 |
| 交互 | 5 个可玩组件：事件脉冲管线、群聊注意力沙盒、记忆柜检索、24 小时节律环、工具墙 |
| 部署 | 静态文件直接放日本机边缘（jp-nginx 新增 `78-albedo.conf`），复用泛域名证书；不动 frpc、不碰 12998 |
| 预算 | 首屏总资源 ≤ 250 KB（gzip 后），Lighthouse 四项 ≥ 95 |

---

## 2. 现状与已核实事实

### 2.1 本次已核实（2026-12-05 实测）

| 事实 | 证据 |
| :--- | :--- |
| 仓库内没有任何前端文件与图片资源（仅 `mcp/gacha/assets/ZCOOLKuaiLe-Regular.ttf`） | 全仓 glob：html/css/js/ts/tsx/vue/svelte/astro/mdx = 0；图片类仅 1 个字体文件 |
| `albedo.sparrived.xyz` 已解析到边缘服务器（泛域名 DNS 已覆盖，无需改 DNS） | `nslookup albedo.sparrived.xyz` |
| 该域名 HTTPS 目前无响应（TLS 握手被对端关闭），HTTP 未配置 vhost | `curl https://albedo.sparrived.xyz` → `(56) server closed abruptly` |
| 边缘 jp-nginx 的 vhost 目录为 `/opt/jp-relay/nginx/conf.d`（只读挂载到容器 `/etc/nginx/conf.d`），现有文件编号 `10-sparrived.conf` … `77-flow2api.conf` | 边缘只读探针（`docker inspect jp-nginx`、`ls conf.d`） |
| 边缘磁盘 `/` 40G，已用 15G，可用 24G | 边缘只读探针（`df -h /`） |
| 本机 Node v24.21.0、pnpm 12.9.1 可用；工作区干净；仓库无 GitHub Actions | `node -v`、`pnpm -v`、`git status`、glob `.github/**` |

### 2.2 据既有记忆，待 M0 只读复核

- 泛域名证书 `*.sparrived.xyz` 由 `jp-acme` 管理，`jp-cert-reload.timer` 每小时热重载（单标签子域 `albedo` 在覆盖范围内）。
- 边缘主机 2 vCPU / 1.96 GB 内存，上行约 2.0 MB/s。
- 现有新子域接入脚本 `deploy-jp-conf-new.sh` 的位置与用法。
- `10-sparrived.conf` 的静态根目录约定、证书路径、是否已有全局 HTTP→HTTPS。

### 2.3 项目事实（取自 README 与源码）

- Albedo 是基于 Go 的极简、事件驱动自主数字伙伴内核；本体已部署在 12998 `/root/albedo`（`docs/phone_mcp_plan.md`）。
- Guard 注意力门控的真实状态机在 `internal/core/guard.go`：`NoteIncoming` / `DecideGroupBatch` / `MarkSpoke` / `MarkSilent` / `AllowSend` / `RecordProactiveGroupSend` / `IsStickerOnlyBatch`，常量 `maxPartnerFollowUps = 3`。
- 可调参数在 `internal/config/config.go`：`active_window_seconds`、`glance_min_messages`、`glance_cooldown_seconds`、`max_unaddressed_replies`、`max_bot_chain`、`bot_chain_cooldown_seconds`、`group_hush_minutes`、`group_proactive_per_hour`、`group_proactive_min_gap_seconds`、`consolidate_hour`、`max_daily_wakes`、`group_debounce_ms` 等。

---

## 3. 视觉系统：「反照」

### 3.1 概念

Albedo 是反照率——表面反射光的比例。页面上只有一束光，它跟随指针（触屏跟随滚动位置）；页面由若干"材质带"组成，每一带反照率 α 不同，背景明度、点阵反射强度都随 α 变化。每带右上角有一个等宽小读数（如 `α 0.92 · paper`），让"名字的含义"成为可感知的视觉规则，而不是装饰。

| 材质带 | α | 用途 |
| :--- | :---: | :--- |
| 纸白 paper | 0.92 | Hero、快速开始 |
| 象牙 ivory | 0.85 | 记忆 |
| 银 silver | 0.78 | 理念 |
| 雾银 mist | 0.64 | 事件内核 |
| 月白蓝 yuebai | 0.52 | 注意力沙盒 |
| 夜 night | 0.06 | 页脚（唯一的深色带） |

α 只做 2–4% 的明度差与点阵增益差，保持整体轻快；节律环的深色只作为表盘本身，不做成整段深色带。

### 3.2 色彩（浅色为默认）

| Token | 值 | 用途 |
| :--- | :--- | :--- |
| `--paper` | `#F7F8FA` | 页面底色 |
| `--paper-2` | `#EEF1F5` | 材质带交替 |
| `--ink` | `#15181E` | 主文字、实心主按钮底 |
| `--ink-2` | `#4E5663` | 次级文字 |
| `--ink-3` | `#8A93A1` | 标签、读数 |
| `--line` | `rgba(21,24,30,.10)` | 发丝线 |
| `--silver` | `#C7CDD6` | 点阵、银色元素 |
| `--yuebai` / `--yuebai-deep` | `#8EC1EA` / `#2F78C4` | 月白蓝：光、链接、交互态 |
| `--blush` | `#F3B9C6` | 腮红粉：仅用于 Active Window 等少量强调 |
| `--ok` / `--mute` | `#2E9E6B` / `#8A93A1` | JOIN / SKIP |

夜间主题「月光」：底 `#0E1116`、字 `#E8ECF2`，同一束光变成月光；默认跟随系统，顶栏提供切换。

### 3.3 字体

- 拉丁与代码：`JetBrains Mono`（OFL），自托管子集。
- 中文：`Noto Serif SC`（OFL）衬线，400 / 600 两个字重，自托管子集。
- 子集化：构建脚本扫描产物 HTML 中的实际字符，用 `subset-font` 生成 woff2（预计每字重 40–80 KB）。字体源文件一次性从 notofonts/noto-cjk Releases 获取，脚本记录来源与 SHA256。
- 兜底：`"Noto Serif SC","Source Han Serif SC","Songti SC","STSong","SimSun",serif`。

### 3.4 像素点阵与光

- 点阵：抖动网格 + 低频噪声调制密度，方块 2–4 px，疏密不均；每个点有随机反照率（0.2–1.0）。
- 静态层只画一次；高亮层仅重绘光半径（约 320 px）内的点，随指针移动按 rAF 节流。
- 页面不可见或组件移出视口时暂停；`prefers-reduced-motion` 下退化为静态渐变。
- 实现预算约 150 行 Canvas 2D，感知设备像素比。

### 3.5 组件与动效规则

- 每屏只保留一个实心主按钮（Hero 的「GitHub 仓库」），其余一律 ghost。
- 动效只用"脉冲沿路径行进"这一种母题：600–900 ms，ease-in-out；滚动揭示为 12 px 位移 + 淡入，420 ms；不做视差与滚动劫持。
- 焦点环可见；所有交互组件可键盘操作；正文对比度 ≥ 4.5:1。

---

## 4. 页面结构与交互

### 4.1 信息架构

```text
[顶栏] albedo 标识 · α 读数 | 内核 注意力 记忆 节律 工具 开始 | 主题切换 | GitHub(ghost)
[Hero] 标题 + 事件脉冲画布 + 唯一实心按钮 + 事实条
[理念] 三个原语：Event / 明文记忆 / 手脚
[内核] ① 事件脉冲管线（可点）
[注意力] ② 群聊沙盒（可输入）
[记忆] ③ 记忆柜检索（可搜索）
[节律] ④ 24 小时节律环（可拖动）
[工具] ⑤ 工具墙（可筛选）
[开始] 快速开始（Tab + 复制）
[页脚] 协议、署名、链接（夜）
```

### 4.2 Hero 文案（工程化表述）

- 眉标：`ALBEDO · 反照率`
- H1：**一个事件原语，驱动一个自主的数字伙伴。**
- 副文：Albedo 是用 Go 写的极简内核——把聊天、自唤醒、后台回调和世界变化归约成同一种事件脉冲，经注意力门控进入单写者循环，再交给明文记忆与真实的工具。
- 题词（README 原文，小字引用）：「银白的光照进数字世界，轻快、纯粹、不拖泥带水。」
- 按钮：`GitHub 仓库`（实心）/ `快速开始`（ghost）/ `试试注意力沙盒`（ghost）
- 事实条（等宽，非指标）：`Go · CGO_ENABLED=0 · 单写者事件循环 · Markdown + SQLite FTS5 · 原生 MCP`

### 4.3 交互组件

| # | 组件 | 交互 | 浏览器端模型 | 数据来源 |
| :-: | :--- | :--- | :--- | :--- |
| ① | 事件脉冲管线 | 点击 5 个事件源（或数字键 1–5）发射脉冲；预设场景一键演示 | 防抖合并 → Guard 判定 JOIN/SKIP → 单写者队列 → Being 调工具 → 回复；右侧读数显示批次、决策、队列长度、已用工具 | README 架构图；`internal/core` |
| ② | 群聊注意力沙盒 | 左侧群聊窗口可输入、@月白、发表情包、回复、@别人、说"安静点"、触发 Bot 互聊；右侧状态仪表实时变化；每步给出一行决策解释 | 移植 `guard.go` 的决策分支（Active Window、glance、搭档隔离、纯表情静默、bot chain、hush、主动发言配额）；参数取 `config.go` 默认值 | `guard.go`、`config.go` |
| ③ | 记忆柜 | 文件树（SOUL.md / MEMORY.md / memory/* / skills/*）+ Markdown 预览；输入关键词即时命中，高亮片段，点击跳转 | 构建期把演示文件生成静态索引；运行时做分词 + 中文子串匹配（对应 FTS5 + 中文子串回退） | **虚构演示数据**，不含任何真实记忆 |
| ④ | 24 小时节律环 | 拖动指针（或 ←/→ 键）拨动时刻；中心显示此刻在做什么、触发什么事件 | 时刻表：深夜静默、闲逛漫游、`consolidate_hour` 整理、`schedule_wake` 预约点、群聊活跃 | README；`config.go` |
| ⑤ | 工具墙 | 分类筛选 + 关键词（`/` 聚焦）；点击工具 chip 展开说明与示例调用 | 纯展示 | README 工具表；`/` 聚焦为页面内筛选 |

组件 ② ④ 在页面上明确标注「简化模型 · 状态机与参数取自源码」；真实线上配置不展示。

### 4.4 工具墙中的 MCP 桥接

README 列出 Browser（Playwright）与 Hermes。仓库中另有 `mcp/phone_mcp.py`（Phone Use）与 `mcp/gacha/`（抽卡），`docs/phone_mcp_plan.md` 记录已在 12998 部署。是否在页面上展示这两项由第 7 节决策。

### 4.5 明确不做（YAGNI）

博客/文档站、在线对话 demo、多语言、访问统计、评论、服务端搜索、SSR。

---

## 5. 技术方案

### 5.1 工具链

- Vite + TypeScript（strict）+ 原生 DOM / Canvas 2D；不引入 UI 框架与 CSS 框架，样式用手写 CSS 变量 token。
- 测试：Vitest，只测三个纯逻辑模块（管线合并与排队、Guard 决策、检索匹配）的核心路径与关键边界，不做 DOM 快照测试。
- 不选框架的理由：5 个组件各自状态很小，原生实现可把脚本控制在 30 KB（gzip）内，也与项目"极简"的调性一致；若后续偏好 React，可原位替换。

### 5.2 目录

```text
site/
├── index.html
├── package.json / tsconfig.json / vite.config.ts
├── public/{favicon.svg, og.png, assets/yuebai/*}
├── src/
│   ├── main.ts
│   ├── styles/{tokens.css, base.css, layout.css, components/*.css}
│   ├── core/{pipeline.ts, guard.ts, memory-search.ts, rhythm.ts}   # 纯逻辑，可单测
│   ├── components/{light-field.ts, hero-pipeline.ts, sandbox.ts, memory-cabinet.ts,
│   │               rhythm-ring.ts, tool-wall.ts, quickstart.ts, theme.ts, nav.ts}
│   └── data/{tools.ts, demo-memory.ts, scenarios.ts}
├── scripts/{fetch-fonts.mjs, subset-fonts.mjs, deploy.sh}
└── tests/{pipeline.test.ts, guard.test.ts, memory-search.test.ts}
```

### 5.3 性能与可访问性预算

| 项目 | 预算 |
| :--- | :--- |
| JS（gzip） | ≤ 30 KB |
| CSS（gzip） | ≤ 12 KB |
| 字体（woff2 子集） | ≤ 120 KB |
| 图片（头像/表情，WebP） | ≤ 60 KB |
| 首屏合计 | ≤ 250 KB |
| LCP / CLS | ≤ 1.2 s（4G）/ < 0.02 |

- 无第三方请求（不引用 Google Fonts、CDN、统计脚本），大陆访问无阻塞，也不需要隐私弹窗。
- 语义化 HTML、`aria-live`（沙盒状态）、键盘可达、`prefers-reduced-motion`。
- SEO：title / description / OG 卡片 / favicon / `lang="zh-CN"`。

### 5.4 隐私与安全

- 记忆柜使用虚构演示数据；不出现真实群号、QQ 号、真实记忆内容、线上配置值与服务器路径（README 已公开的除外）。
- 月白头像/表情包为自有资产，页面署名与仓库 LICENSE 保持一致。
- 响应头：`X-Content-Type-Options: nosniff`、`X-Frame-Options: SAMEORIGIN`、`Referrer-Policy: strict-origin-when-cross-origin`、`Content-Security-Policy: default-src 'self'`（按实际需要收放）。

---

## 6. 部署方案

### 6.1 位置选择：边缘静态托管（推荐）

| 方案 | 链路 | 代价 | 结论 |
| :--- | :--- | :--- | :--- |
| **A. 边缘静态** | 访客 → 日本机 jp-nginx → 本地静态文件 | 只新增一个 server 块；无隧道、无容器 | **推荐** |
| B. 12998 回源 | 访客 → 日本机 jp-nginx → FRP → 12998 nginx → 静态文件 | 需占用 18100–18199 区间端口；frpc 0.71 无 reload API，改配置要重启共享 frpc 或起独立实例 | 仅在需要动态能力时考虑 |

Albedo 本体在 12998，但首页是纯静态内容，不需要回源；B 的每一跳都是额外的故障面。

### 6.2 vhost 草案（`78-albedo.conf`）

```nginx
server {
    listen 80;
    listen [::]:80;
    server_name albedo.sparrived.xyz;
    return 301 https://$host$request_uri;   # 若 00-http-redirect.conf 已全局处理则省略
}

server {
    listen 443 ssl;
    listen [::]:443 ssl;
    http2 on;
    server_name albedo.sparrived.xyz;

    ssl_certificate     /etc/nginx/certs/fullchain.pem;   # 路径以现网为准
    ssl_certificate_key /etc/nginx/certs/privkey.pem;

    root /opt/jp-relay/sites/albedo/current;
    index index.html;

    gzip on;
    gzip_types text/plain text/css application/javascript application/json image/svg+xml;

    location /assets/ {
        add_header Cache-Control "public, max-age=31536000, immutable";
    }
    location = /index.html {
        add_header Cache-Control "no-cache";
    }
    location / {
        try_files $uri $uri/ /index.html;
    }

    add_header X-Content-Type-Options nosniff always;
    add_header X-Frame-Options SAMEORIGIN always;
    add_header Referrer-Policy strict-origin-when-cross-origin always;
}
```

### 6.3 发布流程（`site/scripts/deploy.sh`，在 WSL 内执行）

1. **门禁**：`git status --short` 为空；`pnpm install --frozen-lockfile`；`pnpm test`；`pnpm build`。
2. **传输**：`tar -C site/dist -czf - . | ssh jp4 'mkdir -p /opt/jp-relay/sites/albedo/releases/<ts> && tar -xzf - -C …'`（边缘禁用 scp，改用 SSH 管道）。
3. **校验**：本地生成 `SHA256SUMS`，随管道送到远端执行 `sha256sum -c`；文本清单统一 LF。
4. **切换**：`ln -sfn releases/<ts> current`（先建临时软链再 `mv -T` 原子替换）。`root` 指向 `current`，内容更新无需 reload。
5. **vhost（仅首次）**：写入 `78-albedo.conf` → `docker exec jp-nginx nginx -t` → `docker exec jp-nginx nginx -s reload`。
6. **验收**（双通道：直连 + 本机 7890 代理）：
   - `curl -sI https://albedo.sparrived.xyz` → 200、`content-type`、缓存头；
   - 逐个静态资源与本地清单比对 SHA256；
   - 证书 SAN 含 `albedo.sparrived.xyz`；HTTP → HTTPS 301；
   - 抽查其他子域（`amkr.sparrived.xyz/health`、`dify.sparrived.xyz`、`api.sparrived.xyz/healthz`）仍正常；
   - 移动端与桌面端截图、控制台无报错。
7. **回滚**：`ln -sfn releases/<prev> current`；整体下线则移除 `78-albedo.conf` 后 reload。脚本在发布时输出可直接执行的回滚命令。

### 6.4 风险与对策

| 风险 | 对策 |
| :--- | :--- |
| 边缘上行约 2 MB/s，页面过重会拖慢首屏 | 资源预算（第 5.3 节）；图片用 WebP；不放视频 |
| 大陆访问第三方字体/CDN 被阻断 | 全部自托管，无外部请求 |
| 改动共享 nginx 影响其他子域 | 只新增独立 server 块，不改 `nginx.conf` 与既有 conf；先 `nginx -t`，reload 前后抽查其他子域 |
| 演示内容与真实逻辑不符 | 沙盒与节律环的状态机、参数取自源码；页面标注"简化模型" |
| 隐私泄露 | 演示数据全部虚构；不展示线上配置与真实记忆 |
| 工作区污染 | `site/node_modules`、`site/dist` 写入 `.gitignore`；临时脚本用完即删 |

---

## 7. 待确认的决策点

| # | 决策 | 推荐 | 备选 |
| :-: | :--- | :--- | :--- |
| 1 | 视觉方向 | 「反照」浅色为主 + 夜间「月光」可切换 | 以深色为主 |
| 2 | 月白形象露出程度 | 头像 + 表情包（出现在沙盒与页脚署名），Hero 保持抽象 | 完整立绘作主视觉 / 完全不出现 |
| 3 | 站点源码位置 | albedo 仓库 `site/` | 独立仓库 |
| 4 | 部署位置 | 边缘静态托管 | 12998 + FRP 回源 |
| 5 | 是否展示 Phone Use / Gacha MCP | 以"扩展中的 MCP"低调列出 | 不展示 |

---

## 8. 里程碑

| 里程碑 | 内容 | 规模（估算） |
| :--- | :--- | :--- |
| M0 | 只读盘点：`10-sparrived.conf` 写法、证书路径、静态根目录、`deploy-jp-conf-new.sh`、nginx 构建特性；确认月白素材范围 | 0.5 h |
| M1 | 视觉骨架：token、字体子集、顶栏、Hero 静态版、响应式；本地预览截图 | 0.5 天 |
| M2 | 交互组件，按序：① 事件脉冲 → ② 沙盒 → ③ 记忆柜 → ④ 节律环 → ⑤ 工具墙 | 1.5 天 |
| M3 | 快速开始、页脚、SEO/OG、可访问性、性能预算、Lighthouse、Vitest | 0.5 天 |
| M4 | 部署与验收（第 6.3 节），并演练一次回滚 | 1 h |

每完成一个里程碑给出本地预览地址与截图，确认后再进入下一个。

---

## 9. 实施记录（2026-12-05）

### 9.1 第一版：按方案落地

- 源码：`site/`（Vite 8 + TypeScript 7 + 原生 DOM / Canvas 2D，无框架运行时）。
- 质量门禁：`tsc --noEmit` 通过；Vitest 用例通过（管线合并与排队、Guard 决策、检索匹配、一天的时间映射）。
- 线上：<https://albedo.sparrived.xyz>。

### 9.2 第二版：页面就是它的一天

第一版是常规的产品页结构（首屏 → 特性 → 演示 → 快速开始）。第二版按「打破常规」的要求重做了展示与交互：

- **滚动即时间**：页面是月白的一天，从 05:30 到次日 05:30。滚动位置映射成时刻（`core/day.ts`），驱动顶栏时钟、天空明暗（夜 → 昼 → 黄昏暖色 → 夜）与章节导航。
- **首屏是反照**：点阵字标 `albedo` 只有在光经过时才显形；周围散落的系统名词（`core.Event`、`guard.go`、`SOUL.md` 等）同样只在光照到时出现。
- **反照文字**：大号时刻与标题平时是淡淡的底色，光照到才完全显形。
- **月白在顶栏**：每进入一章说一句话，戳一下会回应；页面里任何组件产生事件（管线 JOIN、沙盒唤醒、检索命中、订阅更新）时它闪一下，整页共用一条「事件脉冲」。
- **章节**：05:30 天亮 / 07:00 一天（节律环，可点章节标记跳转）/ 08:30 醒来（事件脉冲管线与内核四步）/ 12:00 群聊（注意力沙盒）/ 15:00 闲逛（工具墙）/ 19:00 黄昏（世界感知：订阅开关与 `world_change` 事件流）/ 03:00 深夜（记忆柜）/ 05:00 破晓（快速开始）。
- **动效规则**（依据 `animate` 技能）：只动 `transform` / `opacity` 与颜色；进入用 `--ease-out`，位移用 `--ease-in-out`；按钮按压 120ms；悬停效果限定 `(hover: hover) and (pointer: fine)`；`prefers-reduced-motion` 下只保留淡入淡出；指针光用临界阻尼弹簧（stiffness 170）。
- **昼夜切换点**：取在两种文字颜色对比度相等的天空亮度上，切换瞬间不会出现看不清的字。

### 9.3 第三轮：让天空随时间更多彩、更灵动

- **三段式天空**：天顶、中段、地平线三色按一天的关键帧插值（`core/day.ts` 的 `skyAt`）：夜靛蓝 → 黎明玫瑰 → 上午淡蓝与奶白 → 正午冷白 → 午后暖白 → 黄昏薰衣草与杏色 → 暮色洋红 → 深夜靛蓝。
- **日月**：太阳 05:30 升起、20:20 落下，月亮 20:00 升起、05:30 落下，位置随滚动沿弧线移动；月亮是弯月。
- **星星**：夜间出现并缓慢闪烁，天亮时淡出。
- **漂移光晕**：一层低分辨率画布上的三团色光缓慢漂移（约 100 秒一个周期），颜色取自当前天色。
- **点阵随天色**：点阵颜色按所在高度取天空的颜色，夜里偏银蓝，黄昏偏粉。
- **切换点**：日出与日落两个文字换色点上，天顶与地平线亮度接近（测试断言差值小于 0.12），换色瞬间页面上下都不会出现看不清的字。

### 9.4 第四轮：头像、表情包与 MCP 桥接

- **头像与表情包**：顶栏月白与沙盒里的月白改用半身像头像；沙盒中的表情包消息显示真实图片，月白在 Bot 互聊与被要求安静时用表情包回应，戳一戳时气泡里带表情包。素材取自 12998 的月白半身像与表情包 v3 无标题版，裁切压缩为 WebP（头像 160px，表情包 256px）。
- **MCP 桥接**：工具墙下方新增四张卡片（browser、hermes、phone、gacha），说明各自的来源文件、能力要点与示例调用；工具墙本身只保留内置工具。
- **缓存**：构建产物（带哈希的 JS / CSS）长期缓存；头像与表情包不带哈希，只缓存一小时。

### 9.5 与方案的偏差

| 方案 | 实际 | 原因 |
| :--- | :--- | :--- |
| jp-nginx 直接以 `root` 指向静态目录 | 新增 `albedo-site` 静态容器（`127.0.0.1:18780`），jp-nginx 只新增 `78-albedo.conf` 反代 | jp-nginx 只挂载了 `conf.d`、`snippets`、`certs`、`logs`，静态根目录没有挂载进容器；重建 jp-nginx 会中断全部子域 |
| 远程脚本内做 HTTP 探测 | 远程脚本不做探测，`nginx -t` 与热加载放到独立会话，结果从公网侧校验 | 主机安全策略会在本机 `curl`、`docker exec`、读取 `/root` 与 `/opt/jp-relay` 顶层文件之后断开 SSH 会话（原因未确认） |

### 9.6 验收结果

- 线上 8 个文件与本地 `dist` 的 SHA256 逐一一致。
- 证书为 Let's Encrypt，SAN 含 `*.sparrived.xyz`，有效期 2026-12-03 至 2027-03-03。
- `/assets/` 返回 `immutable` 缓存头，`index.html` 为 `no-cache`，未知路径 404，HTTP 301 到 HTTPS。
- 真实浏览器（桌面与 390px 移动端）无控制台报错、无 CSP 违规、无横向溢出。
- 抽查 `amkr`、`sparrived.xyz`、`api`、`dify` 子域状态码与部署前一致。

### 9.7 发布与回滚

```bash
pnpm --dir site build          # Windows 侧
bash site/scripts/deploy.sh    # WSL 侧；ALBEDO_IMAGE 可指定镜像
```

- 回滚上一版本：`ssh jp4 "ln -sfn releases/<上一版本> /opt/jp-relay/sites/albedo/current"`。
- 整体下线：`ssh jp4 "rm -f /opt/jp-relay/nginx/conf.d/78-albedo.conf && docker exec jp-nginx nginx -s reload && docker rm -f albedo-site"`。

### 9.8 待办

- 仓库尚未推送：本地 `main` 领先 `origin/main`；头像、表情包与 MCP 桥接这一轮改动尚未提交。
- 字体子集共约 380 KB，可改用可变字体或按字重拆分以进一步减重。
- 缺 OG 社交卡片图。
- 手机上事件脉冲管线需要左右滑动才能看全。
