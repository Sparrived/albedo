# SAG2 式多跳检索离线实验

验证「命中附带上下文」和「线索补搜」能否让月白更准、更快地找回旧聊天。
本目录是独立实验脚本：只在临时目录里建一个只含合成数据的 `state.db`，不读线上配置、不碰生产库、不上传任何真实聊天记录。

实验有两种模式：

- `-mode retrieval`（默认）：不需要模型，只测检索层。脚本用题面里的词做首轮检索，测证据是否进了交给模型的文本。
- `-mode agent`：模型在环。模型自己调用 `search_history`、自己回答，再用同一个模型评卷。

## 检索层模式测不到什么

检索层模式里 A/B/C 三组都只用脚本化的首轮检索词，没有模型参与。下面这些只能从 agent 模式得到：

- 回答正确率、无答案时乱答次数（对照组只测到「诱导消息是否进了上下文」）
- 模型调用次数、模型计的输入 token
- 端到端耗时（表里的耗时只含检索、窗口查询和拼文本）
- A 组里「Agent 自己决定再搜一次」的能力
- C 组里「证据够了就停」的触发判断

## 复现

在仓库根目录执行（Go 1.24）：

```bash
go test ./experiments/sag2-multihop                      # 数据集校验与核心逻辑单测
go run ./experiments/sag2-multihop -diag                 # 主快照 36 题 + FTS5/LIKE 路径诊断
go run ./experiments/sag2-multihop -snapshot control     # 删掉后续结果的对照快照 15 题
go run ./experiments/sag2-multihop -set holdout          # 未参与调参的留出集 10 题
go run ./experiments/sag2-multihop -budget 800 -batches 1   # 紧预算敏感性
go run ./experiments/sag2-multihop -scale-blocks 1000 -batches 7 -min-calls 8 \
    -expect experiments/sag2-multihop/results/main.json  # 4.5 万条规模下的检索耗时
```

模型在环（密钥从环境变量读，不写进任何文件）：

```powershell
$env:AMKR_API_KEY = '<你的密钥>'
go run ./experiments/sag2-multihop -mode agent -base-url https://amkr.sparrived.xyz -model deepseek-v4.1-flash
go run ./experiments/sag2-multihop -mode agent -base-url https://amkr.sparrived.xyz -model deepseek-v4.1-flash -snapshot control
go run ./experiments/sag2-multihop -mode agent -base-url https://amkr.sparrived.xyz -model deepseek-v4.1-flash -set holdout
```

常用参数：`-groups A,B,C,Co,C3,Cv1`、`-budget`（每题证据字符预算，三组相同）、`-dump T1,A4`（打印证据文本）、
`-out`（逐题结果写 JSON）。结果摘要在 `results/*.txt`，逐题结果在 `results/*.json`。
agent 模式只用 `-groups A,B,C`，另有 `-questions T1,D3`（只跑这几题）和 `-max-rounds`（A/B 模型最多检索几轮，默认 4）。

## 组定义

| 组 | 做法 |
| --- | --- |
| A | 当前实现：直接执行线上 `search_history` 工具，单轮 |
| B | A 的命中 + 每条命中附带原文和同会话前后各 2 条消息，合并重叠片段，保留消息 ID、时间、发言人 |
| C | B + 总是补搜 1 轮（最多 2 个线索）。触发条件是「总是」，代表无模型时触发判断的上界 |
| Co | B + 只在首轮缺必要证据时补搜。**用到了标注**，只作诊断，表示触发判断完美时的上界 |
| C3 | 同 C，线索上限 3 |
| Cv1 | 同 C，但用初版线索启发式 |

agent 模式下三组的含义：

| 组 | 做法 |
| --- | --- |
| A | 线上 `search_history` 工具；模型自己决定检索几轮（最多 4 轮），自己回答 |
| B | 同样的循环，工具输出换成带上下文、带消息 ID 的格式 |
| C | B 的循环，模型首轮检索之后插入一次系统补搜：规划器（同一个模型）判断首轮证据是否足够，不够就从命中原文里提取最多 2 个线索词，系统用现有检索补搜 1 轮；没有新词、结果重复或预算不足就停，并提示模型「找不到结局就回答未知」；之后模型照常继续 |

三组共用同一系统提示（SOUL.md + MEMORY.md）、同一个工具定义、同一个预算。评卷用同一个模型，
标准答案是标注里的答案；对照快照和「没有答案」的题，标准答案是「未知」，给出任何确定结论都算乱答。
评卷调用不计入被评组的调用次数、token 和耗时。agent 模式的端到端耗时从第一次模型调用前算到拿到最终回答。

B/C 的窗口复用现有的 `Store.EventWindowAroundSeq`（同 channel、±2 条、仅 user/assistant），
检索复用 `Store.SearchHistoryWithMedia`，没有新数据库，也没有专用模型。
B/C 的输出格式只存在于本目录，没有改 `internal/`。

## 数据

- `testdata/corpus.json`：172 条合成消息，4 个通道（私聊、租房群、骑行群、公司群）+ 3 条 internal 事件，2026-11-01 ~ 11-25。
- `testdata/questions.json`：36 题，直接查找 8、别名/指代 8、跨时间追踪 8、同名干扰 6、没有答案 6。
- `testdata/holdout/`：10 题留出集，线索启发式定稿后只跑了一次，没有再调。
- `testdata/SOUL.md`、`MEMORY.md`：常驻记忆，三组相同，原样放进工作区。

标注规则：

- `query` 是脚本化的首轮检索词，必须是题面的子串（`validate()` 会检查），不含答案侧的词。
- `evidence` 是「答对且不张冠李戴」所必需的消息。跨时间题需要「设定 + 结果」两条，其余题型取答案所在消息。
- `distractors` 是长得像答案但不是的消息（同名干扰、别人家的同类事）。
- `control_delete` 是对照快照里删掉的结果消息；删掉后正确答案是「未知」。
- 答案、证据、干扰项都不传给检索器，只用于评分。

## 指标

- 证据找齐：必要证据全部出现在交给模型的文本里。
- 诱导消息暴露：干扰项（或对照快照里的 `control_forbidden`）出现在文本里。
- 检索调用 / 窗口查询：实际执行的 `SearchHistoryWithMedia` / `EventWindowAroundSeq` 次数。
- 证据字符：交给模型的文本的字符数（runes）。不是 token。
- 检索耗时：本机 `time.Now()` 粒度约 1 ms，单次计时不可靠，所以每题跑若干批、每批至少 30 ms，
  取「批总耗时 / 调用次数」，再取各批中位数。

## 线索启发式的修正记录

C 组的线索提取是无模型环境下的替身（`clues.go`），在 36 道开发题上改过三轮，留出集没有参与：

1. 初版（Cv1）按「长度 × IDF」打分，并排除题面里出现过的词。结果把「房东」「改约」这类只在邻居里出现的词当线索，
   补搜只捞回已见过的消息；也把题面里有但首轮没检索的词（如「新接口」）排除了。
2. 改为只排除已检索过的词；线索必须能指向首轮没展示过的消息，并按「IDF × (1 + ln 新消息数)」打分。
3. 允许把已检索词的更短子串当候选（「发票抬头」→「抬头」），因为那是更宽的查询。

已知缺陷：词频上限是语料的 3%，语料很小时会把候选全卡掉（留出集 H4 就是这样失败的）；
n-gram 提取跨不了词形和语义（留出集 H7「车胎→补胎」、开发集 T5「牙疼→智齿」、T8「失眠→睡眠」）。
真实系统里这一步应由模型来做。

## 目录

| 文件 | 内容 |
| --- | --- |
| `main.go` | 命令行、建库、计时、指标与报表 |
| `dataset.go` | 语料与题目的加载、校验、快照 |
| `retrieval.go` | A/B/C 三组检索与片段合并 |
| `clues.go` | 线索提取启发式（两版）与通用停用词表 |
| `harness_test.go` | 数据集校验、片段合并、预算截断、线索提取的单测 |
| `agent.go` | 模型在环的 A/B/C 循环、规划器、评卷与报表 |
