# Albedo 群梗与自然表达模块（`internal/meme`）设计文档

> 目标：让月白（Albedo）在群聊与私聊中**听得懂黑话、接得住玩笑、化用得自然**，同时不破坏 `SOUL.md` 原有人格与上游 Prompt KV Cache。

---

## 1. 设计原则与核心取舍

本模块借鉴了 `MaiBot` 的「三阶段自一致性黑话推断」与「情境 → 表达二元组」，以及 `README.md` 的「后台异步学习 → SQLite 存储 → 热路径零 LLM 注入」架构，并针对 Albedo 的单循环 Go 内核做了以下适配与改进：

1. **全局统一梗库（无群/私聊隔离）**：所有群聊和私聊学到的黑话（`meme_jargons`）与接梗表达（`meme_expressions`）共享同一个全局池，做到“在一个群或私聊里懂的梗，换个群也能自然接上”。学习游标 `meme_cursors` 仍按 `channel` 独立推进，以确保 `events.seq` 和 `±3` 上下文证据窗口精确无串台。
2. **私聊也学 + 潜水也学**：利用 `events` 表无损落盘的特性，不论是私聊（`qq:private:*`）还是群聊潜水期间（`DecisionStoreOnly`）积累的真实人类发言，都会按 `seq` 游标触发后台学习。已过滤 `NapCat.KnownBotIDs`、机器人自身（`role='assistant'`）、`/` 斜杠指令、URL 与代码块。
3. **AI 预审通过即自动启用**：`expression_self_reflect` 默认为 `true`，通过一次批量 Fail-Closed AI 审核的表达/接梗条目直接写入为 `active` 状态；主人临雀可随时通过 `manage_meme` 工具或 `albedo meme` CLI 进行 `teach` / `pin` / `disable`。
4. **100% 保护 Prompt KV Cache**：绝不修改 `Being.buildSystemPrompt()`。热路径匹配出的参考块只在 `Being.buildTurnMessages()` 中拼入本轮触发 `user` 消息，保证系统提示前缀跨轮次完全静态。
5. **纯 Go 零 CGO**：复用 `state.db`（`modernc.org/sqlite`），不引入 Python、`jieba` 或外部向量库。

---

## 2. 架构总览

```text
  persistEvents() ──▶ state.db (events.seq)
                            │
        ┌───────────────────┴───────────────────┐
        ▼                                       ▼
  后台异步学习 (Engine.ObserveChannel)      热路径零 LLM 注入 (BuildTurnHint)
   ├─ 独立游标 + 冷却 + 并发信号量(2)        ├─ 内存读写缓存 (sync.RWMutex)
   ├─ JargonLearner                         ├─ MatchJargons (边界安全 + 字符预算)
   │   ├─ 机械缓存召回（累加真实 seen_count） └─ SelectExpressions (四道防尴尬门控)
   │   ├─ LLM 抽取新候选词                             │
   │   └─ 跨门槛 [3,8,20,60] 并发三阶段推断             ▼
   └─ ExpressionLearner                     插入 buildTurnMessages 本轮 user 消息
       ├─ 抽取 {kind, situation, triggers, style}  (& shouldJoinFromGlance 轻量附注)
       ├─ 单批 Fail-Closed AI 预审
       └─ 归一化 + Bigram Jaccard 去重合并
```

---

## 3. 子系统细节

### 3.1 黑话 / 梗词典（`internal/meme/jargon.go`）
- **真实频次计数**：每批消息先扫描已有词条（`MatchesTerm`）累加 `seen_count` 与 `evidence_seqs`，再抽新词。
- **并发三阶段自一致性推断**：当 `seen_count` 跨过 `jargon_thresholds`（默认 `[3, 8, 20, 60]`）时，回查 `events` 重建 `±3` 条聊天上下文（保留表情包 caption 描述），并发执行 `with_context`（输出 `meaning` + `vibe`）与 `content_only`，再由 `compare` 判定是否为黑话：
  - `is_similar = false` → `active`（达到最大门槛后转 `settled`）；
  - `is_similar = true` → `rejected`（普通词，保留原有释义不覆盖）；
  - 任一步失败 → 静默跳过，等待下一门槛。
- **边界安全匹配（`MatchesTerm`）**：
  - 纯 ASCII 词（如 `gg`、`6`）要求前后非字母数字（不会误中 `bigger`、`2026`）；
  - 单字中文或 `exact_punct` 模式要求前后为句首/尾、空白或标点（置顶单字梗“典”不会误中“字典”）。

### 3.2 接梗与表达习惯库（`internal/meme/expression.go`）
- **双类型建模**：`riff`（群友立 flag/起哄时的互动接梗）与 `phrasing`（特定情绪下的地道语态）。
- **显式 `triggers` + 纯 Go 词素匹配**：抽取时即生成 `triggers` 关键词，运行期结合 `ExtractTokens`（ASCII 词 + 去停用词的 CJK 2/3-gram）算分，无需 `jieba` 或向量模型。
- **写入去重合并**：与全库（含 `disabled`）做 `style_norm` 完全匹配、Style Bigram Jaccard ≥ 0.72 或 Situation Jaccard ≥ 0.75 + 触发词重叠比对；已禁用条目永不被复活。
- **四道防口癖 / 防尴尬门控**：
  1. **零相关 = 零注入**：无触发词命中且语境词重叠 < 2 时直接返回空，绝不退回高频兜底；
  2. **单条冷却**：默认 `900s` 内不重复提示同一条表达；
  3. **自发抑重**：对比月白自己在该通道最近 6 条 `assistant` 回复，近期刚用过的说法自动跳过；
  4. **批内去重与预算**：批内候选 Style Bigram Jaccard ≥ 0.50 跳过，单轮默认最多注入 2 条。

---

## 4. 配置项（`config.yaml`）

```yaml
llm:
  meme_task: meme_learn          # 可选廉价快模型任务；未绑定时自动 30m 退避回落到 glance_task -> chat_task

meme:
  enabled: true                  # 是否启用（默认 true）
  disabled_channels: []          # 可选黑名单通道
  min_messages_per_batch: 12     # 攒够 N 条人类消息触发学习
  idle_flush_min_messages: 6     # 安静超过 idle_flush_minutes 后 >=6 条也会触发
  idle_flush_minutes: 5
  learn_cooldown_seconds: 120    # 单通道单 learner 冷却
  jargon_thresholds: [3, 8, 20, 60]
  jargon_max_inject: 6
  expression_max_inject: 2
  expression_cooldown_seconds: 900
  expression_self_reflect: true  # Fail-Closed AI 预审，通过即 active
  max_inject_chars: 650          # 每轮注入硬字符预算
```

---

## 5. 管理与排错入口

1. **对话内工具 `manage_meme`**：
   - 只读：`list`、`stats`；
   - 主人专属写入（校验 `tc.TriggerIsMaster`）：`teach_jargon`、`teach_expression`、`disable`（支持按 `id` 或按 `query` 禁用口癖）、`enable`、`pin`。
2. **CLI 子命令 `albedo meme`**：
   - `albedo meme stats -config data/yuebai/config.yaml`
   - `albedo meme list -config data/yuebai/config.yaml [-type jargon|expr] [-status ...] [-query ...]`
   - `albedo meme inspect -config data/yuebai/config.yaml -id <id>`（查看原文窗口与三阶段推理日志）
   - `albedo meme teach -config data/yuebai/config.yaml -term "..." -meaning "..." [-vibe "..."] [-match auto|exact_punct]`
   - `albedo meme disable|enable|pin -config data/yuebai/config.yaml [-type jargon|expr] -id <id>`（`disable` 也支持 `-query "..."`）
