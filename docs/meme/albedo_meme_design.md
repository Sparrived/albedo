# Albedo 群梗与黑话词典模块（`internal/meme`）设计文档

> 目标：让月白（Albedo）在群聊与私聊中**听得懂圈内黑话、看得懂语境梗点（`meaning` + `vibe`）**，其余语气和接梗表达完全交由强主模型结合 `SOUL.md` 自主自然发挥，不做生硬的句式模板库，也不破坏上游 Prompt KV Cache。

---

## 1. 设计原则与核心取舍

1. **只保留黑话/梗词典，不设表达句式库**：对强模型而言，知道“群友在说什么黑话、是什么调侃语境（`vibe`）”就足以自然接梗；强行注入别人说过的一次性表达句反而容易尴尬或带偏人设。
2. **全局统一梗库（无群/私聊隔离）**：所有群聊与私聊学到的词条共享同一张 `meme_jargons` 表（游标 `meme_cursors` 按 `channel` 独立推进以重建精确上下文窗口）。
3. **私聊也学 + 潜水也学**：利用 `events` 表无损落盘，不论私聊还是群聊潜水期间（`DecisionStoreOnly`）积累的真实人类发言都会触发后台学习；自动排除 `KnownBotIDs`、机器人自身、`/` 指令、URL 与代码块。
4. **频次门槛 + 三阶段自一致性防幻觉**：先积累真实出现频次，跨过 `jargon_thresholds`（默认 `[3, 8, 20, 60]`）才触发「带上下文推断 ∥ 仅看词本身推断 → 对比判定」，从结构上过滤掉偶发口水词和普通词。
5. **100% 保护 Prompt KV Cache**：绝不修改 `Being.buildSystemPrompt()`，匹配到的参考块只在 `Being.buildTurnMessages()` 拼入本轮触发 `user` 消息。
6. **纯 Go 零 CGO**：复用 `state.db`（`modernc.org/sqlite`），零外部服务依赖。

---

## 2. 架构总览

```text
  persistEvents() ──▶ state.db (events.seq)
                            │
        ┌───────────────────┴───────────────────┐
        ▼                                       ▼
  后台异步学习 (Engine.ObserveChannel)      热路径零 LLM 注入 (BuildTurnHint)
   ├─ 游标 + 冷却 + 并发信号量(2)            ├─ 内存读写缓存 (sync.RWMutex)
   ├─ 机械缓存召回（累加真实 seen_count）     ├─ MatchJargons (边界安全 + 字符预算)
   ├─ LLM 抽取新候选词                             │
   └─ 跨门槛 [3,8,20,60] 并发三阶段推断             ▼
      (with_context ∥ content_only → compare)  插入 buildTurnMessages 本轮 user 消息
      输出 meaning + vibe                      (& shouldJoinFromGlance 轻量附注)
```

---

## 3. 核心机制

- **边界安全匹配（`MatchesTerm`）**：
  - 纯 ASCII 词（如 `gg`、`6`）要求前后非字母数字（不误中 `bigger`、`2026`）；
  - 单字中文或 `exact_punct` 模式要求前后为句首/尾、空白或标点（置顶单字梗“典”不误中“字典”）。
- **并发三阶段自一致性推断**：
  - 回查 `events` 重建 `±3` 条上下文窗口（保留表情包 `caption` 描述），并发跑 `with_context`（输出 `meaning` + `vibe`）与 `content_only`，再经 `compare` 判定：
    - `is_similar = false` → `active`（达到最大门槛后转 `settled`）；
    - `is_similar = true` → `rejected`（普通词，保留旧释义不覆盖）；
    - 任一步失败 → 静默跳过，等待下一门槛。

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
  learn_cooldown_seconds: 120    # 单通道学习最小冷却
  jargon_thresholds: [3, 8, 20, 60]
  jargon_max_inject: 6           # 单轮最多注入黑话条数
  max_inject_chars: 450          # 每轮注入硬字符预算
```

---

## 5. 管理与排错入口

1. **对话内工具 `manage_meme`**：
   - 只读：`list`、`stats`；
   - 主人专属写入（校验 `tc.TriggerIsMaster`）：`teach`（置顶词条）、`disable`（按 `id` 或 `query` 禁用）、`enable`、`pin`。
2. **CLI 子命令 `albedo meme`**：
   - `albedo meme stats -config data/yuebai/config.yaml`
   - `albedo meme list -config data/yuebai/config.yaml [-status ...] [-query ...]`
   - `albedo meme inspect -config data/yuebai/config.yaml -id <id>`（查看原文窗口与三阶段推理日志）
   - `albedo meme teach -config data/yuebai/config.yaml -term "..." -meaning "..." [-vibe "..."] [-match auto|exact_punct]`
   - `albedo meme disable|enable|pin -config data/yuebai/config.yaml -id <id>`（`disable` 也支持 `-query "..."`）
