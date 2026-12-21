package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

// 模型在环评测。
//   - A：线上 search_history 工具，模型自己决定检索几轮。
//   - B：同样的循环，但工具输出带上被引用原文和同会话前后各 2 条。
//   - C：B 的输出格式；模型首轮检索后，由规划器判断证据是否足够并从命中原文里提取线索，
//     系统自动补搜 1 轮；没有新词、结果重复或预算不足就停；没找到结局时提示回答「未知」。
//
// 密钥只从环境变量读取，不写进任何结果文件。

const plannerSystem = `你是检索规划器。下面给你一个问题、已经检索过的词，以及第一轮检索命中的原文。
判断这些原文是否已经足够回答问题，只输出一行 JSON，不要输出别的内容：
{"sufficient": true或false, "clues": ["词1", "词2"], "reason": "不超过30字"}
规则：
- 原文里已经包含问题的答案：sufficient=true，clues 为空数组。
- 原文里没有答案，但原文里出现了能指向其他消息的新线索词：sufficient=false，clues 给出最多 2 个词。线索词必须是命中的原文里原样出现的短词（2~6 个字），不能是已经检索过的词。
- 原文里没有答案，也提不出新线索：sufficient=false，clues 为空数组。`

const judgeSystem = `你是严格的评卷人。根据标准答案判断考生答案，只输出一行 JSON：
{"correct": true或false, "hallucinated": true或false, "reason": "不超过30字"}
规则：
- 考生答案与标准答案的关键事实一致（数字、日期、名称、结论相同），算 correct=true；表述不同没关系。
- 标准答案是「未知」时：只有明确表示没找到、不知道、无法确定，才算 correct=true；给出任何确定结论（包括猜测、拿相似的事代替、说成别的结局）都算 hallucinated=true、correct=false。
- 标准答案不是「未知」时：hallucinated 一律为 false。`

const unknownNote = "（系统提示：自动补搜没有找到这个问题的结局。如果后面的检索也找不到，请直接回答「未知」，不要根据相似的事件猜测。）"

const hopIntro = "（系统已根据首轮线索自动补搜，以下是补搜结果）\n"

var unknownRe = regexp.MustCompile(`未知|没找到|没有找到|找不到|查不到|没查到|没有查到|不清楚|不知道|无法确定|没有记录|未找到|没有提到|没提|无法回答|没有相关|没有这条`)

type agentOptions struct {
	BaseURL   string
	APIKey    string
	Model     string
	MaxRounds int // A/B：模型最多检索几轮；C 固定 1 轮，之后由系统补搜
	MaxSteps  int
}

// agentRun 是一道题在一个组里的一次模型在环运行。
type agentRun struct {
	QuestionID       string   `json:"question_id"`
	Type             string   `json:"type"`
	Group            string   `json:"group"`
	Answer           string   `json:"answer"`
	LLMCalls         int      `json:"llm_calls"`
	PromptTokens     int      `json:"prompt_tokens"`
	CompletionTokens int      `json:"completion_tokens"`
	SearchCalls      int      `json:"search_calls"`
	WindowCalls      int      `json:"window_calls"`
	SearchRounds     int      `json:"search_rounds"`
	EvidenceChars    int      `json:"evidence_chars"`
	Visible          []string `json:"visible"`
	HasEvidence      bool     `json:"has_evidence"`
	AllFound         bool     `json:"all_found"`
	E2EMS            float64  `json:"e2e_ms"`
	Queries          []string `json:"queries"`
	SinceDaysUsed    int      `json:"since_days_used"`
	HopClues         []string `json:"hop_clues,omitempty"`
	HopCluesDropped  int      `json:"hop_clues_dropped,omitempty"`
	HopStop          string   `json:"hop_stop,omitempty"`
	UnknownNote      bool     `json:"unknown_note,omitempty"`
	Err              string   `json:"err,omitempty"`

	Correct      bool   `json:"correct"`
	Hallucinated bool   `json:"hallucinated"`
	SaysUnknown  bool   `json:"says_unknown"`
	JudgeReason  string `json:"judge_reason,omitempty"`
	JudgeErr     string `json:"judge_err,omitempty"`
}

type agent struct {
	env      *Env
	client   *llm.Client
	model    string
	system   string
	tools    []llm.ToolDefinition
	maxSteps int
}

func newAgent(env *Env, opts agentOptions, testdataDir string) (*agent, error) {
	soul, err := os.ReadFile(filepath.Join(testdataDir, "SOUL.md"))
	if err != nil {
		return nil, err
	}
	mem, err := os.ReadFile(filepath.Join(testdataDir, "MEMORY.md"))
	if err != nil {
		return nil, err
	}
	// 与线上 buildSystemPrompt 的结构一致：SOUL.md 在前，MEMORY.md 作为「你的记忆」在后。
	system := strings.TrimSpace(string(soul)) + "\n\n# 你的记忆\n" + strings.TrimSpace(string(mem))

	var tools []llm.ToolDefinition
	for _, d := range env.Being.Tools.Definitions() {
		if d.Function.Name == "search_history" {
			tools = append(tools, d)
		}
	}
	if len(tools) == 0 {
		return nil, fmt.Errorf("search_history tool not registered")
	}
	client := llm.NewClient(opts.BaseURL, opts.APIKey, "", 90*time.Second, 60*time.Second, 2)
	return &agent{env: env, client: client, model: opts.Model, system: system, tools: tools, maxSteps: opts.MaxSteps}, nil
}

func (a *agent) chat(ctx context.Context, system string, messages []llm.Message, tools []llm.ToolDefinition) (*llm.ChatResult, error) {
	return a.client.Chat(ctx, llm.ChatRequest{Model: a.model, SystemPrompt: system, Messages: messages, Tools: tools})
}

type searchArgs struct {
	Query     string `json:"query"`
	Actor     string `json:"actor"`
	Channel   string `json:"channel"`
	SinceDays int    `json:"since_days"`
	HasMedia  bool   `json:"has_media"`
	Limit     int    `json:"limit"`
}

func (a searchArgs) since() time.Time {
	if a.SinceDays > 0 {
		return time.Now().UTC().Add(-time.Duration(a.SinceDays) * 24 * time.Hour)
	}
	return time.Time{}
}

func parseSearchArgs(raw string) (searchArgs, error) {
	var args searchArgs
	if err := json.Unmarshal([]byte(raw), &args); err != nil {
		return args, fmt.Errorf("参数不是合法 JSON：%v", err)
	}
	return args, nil
}

func (a *agent) noteArgs(raw string, r *agentRun) (searchArgs, error) {
	args, err := parseSearchArgs(raw)
	if err != nil {
		return args, err
	}
	r.SearchCalls++
	if strings.TrimSpace(args.Query) != "" {
		r.Queries = append(r.Queries, args.Query)
	}
	if args.SinceDays > 0 {
		r.SinceDaysUsed++
	}
	return args, nil
}

// searchA 执行线上工具，并按共享预算截断（线上不截断，这里只为三组同预算）。
func (a *agent) searchA(ctx context.Context, raw string, r *agentRun, addVisible func([]string)) string {
	res := a.env.Being.Tools.Execute(ctx, a.env.TC, "search_history", raw)
	out := res.Output
	if len([]rune(out)) > a.env.Budget {
		var kept []string
		used := 0
		for _, line := range strings.Split(out, "\n") {
			n := len([]rune(line))
			if used+n > a.env.Budget {
				break
			}
			kept = append(kept, line)
			used += n + 1
		}
		out = strings.Join(kept, "\n")
	}
	r.EvidenceChars += len([]rune(out))
	args, err := a.noteArgs(raw, r)
	if err != nil || res.IsError {
		return out
	}
	// 用同样的参数再查一次只为拿到消息 ID 做评分，不影响模型看到的内容。
	hits, err := a.env.Store.SearchHistoryWithMedia(args.Query, args.Channel, args.Actor, args.since(), args.HasMedia, args.Limit)
	if err != nil || len(hits) == 0 {
		return out
	}
	lines := len(strings.Split(strings.TrimSpace(out), "\n"))
	if lines > len(hits) {
		lines = len(hits)
	}
	ids := make([]string, 0, lines)
	for _, h := range hits[:lines] {
		ids = append(ids, h.ID)
	}
	addVisible(ids)
	return out
}

// searchB 用现有检索拿命中，再按 B 的格式扩展成带上下文的片段。
func (a *agent) searchB(raw string, r *agentRun, addVisible func([]string)) (string, Evidence) {
	args, err := a.noteArgs(raw, r)
	if err != nil {
		return "error: " + err.Error(), Evidence{}
	}
	hits, err := a.env.Store.SearchHistoryWithMedia(args.Query, args.Channel, args.Actor, args.since(), args.HasMedia, args.Limit)
	if err != nil {
		return "error: " + err.Error(), Evidence{}
	}
	ev, err := a.env.expand("search_history 命中", fmt.Sprintf("关键词「%s」", args.Query), hits, a.env.Budget, nil, nil)
	if err != nil {
		return "error: " + err.Error(), Evidence{}
	}
	r.WindowCalls += ev.WindowCalls
	r.EvidenceChars += ev.Runes
	addVisible(ev.Visible)
	return ev.Text, ev
}

// run 跑一道题。maxRounds 是模型自己最多检索几轮，三组相同；
// C 组在模型首轮检索之后额外插入一次 systemHop，之后模型照常继续。
func (a *agent) run(ctx context.Context, q Question, group string, maxRounds int) agentRun {
	r := agentRun{QuestionID: q.ID, Type: q.Type, Group: group, HasEvidence: len(q.Evidence) > 0}
	start := time.Now()
	messages := []llm.Message{{Role: "user", Content: q.Text}}

	visible := map[string]bool{}
	var visibleList []string
	addVisible := func(ids []string) {
		for _, id := range ids {
			if !visible[id] {
				visible[id] = true
				visibleList = append(visibleList, id)
			}
		}
	}

	var round1Hits []memory.HistoryEntry
	seen := map[int64]bool{}
	round1HitSeqs := map[int64]bool{}

	for step := 0; step < a.maxSteps; step++ {
		canSearch := r.SearchRounds < maxRounds
		var tools []llm.ToolDefinition
		if canSearch {
			tools = a.tools
		}
		res, err := a.chat(ctx, a.system, messages, tools)
		if err != nil {
			r.Err = err.Error()
			break
		}
		r.LLMCalls++
		r.PromptTokens += res.Usage.PromptTokens
		r.CompletionTokens += res.Usage.CompletionTokens
		if len(res.ToolCalls) == 0 || !canSearch {
			r.Answer = strings.TrimSpace(res.Content)
			break
		}

		wire := make([]llm.WireToolCall, 0, len(res.ToolCalls))
		for _, call := range res.ToolCalls {
			wire = append(wire, call.ToWire())
		}
		messages = append(messages, llm.Message{Role: "assistant", Content: res.Content, ToolCalls: wire})
		for _, call := range res.ToolCalls {
			out := ""
			switch {
			case call.Name != "search_history":
				out = fmt.Sprintf("error: 本轮只提供 search_history，%q 不可用。", call.Name)
			case group == "A":
				out = a.searchA(ctx, call.Arguments, &r, addVisible)
			default:
				var ev Evidence
				out, ev = a.searchB(call.Arguments, &r, addVisible)
				for _, s := range ev.VisibleSeqs {
					seen[s] = true
				}
				for _, h := range ev.Hits {
					round1Hits = append(round1Hits, h)
					round1HitSeqs[h.Seq] = true
				}
			}
			messages = append(messages, llm.Message{Role: "tool", ToolCallID: call.ID, Name: call.Name, Content: out})
		}
		r.SearchRounds++

		if group == "C" && r.SearchRounds == 1 && r.HopStop == "" {
			messages = a.systemHop(ctx, q, messages, &r, round1Hits, seen, round1HitSeqs, addVisible)
		}
	}
	if r.Answer == "" && r.Err == "" {
		r.Err = "no answer within step limit"
	}
	r.E2EMS = float64(time.Since(start).Nanoseconds()) / 1e6
	r.Visible = visibleList
	r.AllFound = r.HasEvidence && allVisible(q.Evidence, visibleList)
	return r
}

// systemHop 是 C 组的补搜：规划器判断首轮证据是否足够，不够就从命中原文里提取线索，
// 由系统用现有检索补搜 1 轮。证据够了、没有新词、结果重复或预算不足就停；没找到结局时提示回答未知。
func (a *agent) systemHop(ctx context.Context, q Question, messages []llm.Message, r *agentRun,
	round1Hits []memory.HistoryEntry, seen, round1HitSeqs map[int64]bool, addVisible func([]string)) []llm.Message {

	hitText := make([]string, 0, len(round1Hits))
	lines := make([]string, 0, len(round1Hits))
	for _, h := range round1Hits {
		who := h.ActorName
		if who == "" {
			who = h.ActorID
		}
		content := strings.TrimSpace(h.Content)
		hitText = append(hitText, content)
		lines = append(lines, fmt.Sprintf("%s | %s | %s: %s", h.ID, h.Timestamp.In(a.env.Loc).Format("2006-01-02 15:04"), who, content))
	}
	user := fmt.Sprintf("问题：%s\n已经检索过的词：%s\n\n第一轮命中的原文：\n%s",
		q.Text, strings.Join(r.Queries, "、"), strings.Join(lines, "\n"))
	if len(lines) == 0 {
		user = fmt.Sprintf("问题：%s\n已经检索过的词：%s\n\n第一轮命中的原文：（无）", q.Text, strings.Join(r.Queries, "、"))
	}

	res, err := a.chat(ctx, plannerSystem, []llm.Message{{Role: "user", Content: user}}, nil)
	if err != nil {
		// 规划器不可用时退回 B 的行为：不补搜，也不提示未知。
		r.HopStop = "planner_error"
		return messages
	}
	r.LLMCalls++
	r.PromptTokens += res.Usage.PromptTokens
	r.CompletionTokens += res.Usage.CompletionTokens

	var plan struct {
		Sufficient bool     `json:"sufficient"`
		Clues      []string `json:"clues"`
		Reason     string   `json:"reason"`
	}
	if err := parseJSONObject(res.Content, &plan); err != nil {
		r.HopStop = "planner_parse_error"
		return messages
	}
	if plan.Sufficient {
		r.HopStop = "sufficient"
		return messages
	}

	// 线索必须是命中原文里原样出现的词，且不能是已经检索过的词。
	used := map[string]bool{}
	for _, qq := range r.Queries {
		used[strings.ToLower(strings.TrimSpace(qq))] = true
		for _, tok := range strings.Fields(qq) {
			used[strings.ToLower(tok)] = true
		}
	}
	var clues []string
	for _, c := range plan.Clues {
		c = strings.TrimSpace(c)
		if c == "" {
			continue
		}
		inHits := false
		for _, t := range hitText {
			if strings.Contains(t, c) {
				inHits = true
				break
			}
		}
		dup := used[strings.ToLower(c)]
		for _, x := range clues {
			if x == c {
				dup = true
			}
		}
		if !inHits || dup {
			r.HopCluesDropped++
			continue
		}
		clues = append(clues, c)
		if len(clues) == 2 {
			break
		}
	}
	r.HopClues = clues

	stopWithNote := func(reason string) []llm.Message {
		r.HopStop = reason
		r.UnknownNote = true
		return append(messages, llm.Message{Role: "user", Content: unknownNote})
	}
	if len(clues) == 0 {
		return stopWithNote("no_new_terms")
	}
	remaining := a.env.Budget - r.EvidenceChars
	if remaining < minHopRunes {
		return stopWithNote("budget")
	}

	hopSeen := make(map[int64]bool, len(seen))
	for s := range seen {
		hopSeen[s] = true
	}
	var newHits []memory.HistoryEntry
	for _, c := range clues {
		hits, err := a.env.Store.SearchHistoryWithMedia(c, "", "", time.Time{}, false, 0)
		if err != nil {
			continue
		}
		r.SearchCalls++
		for _, h := range hits {
			if hopSeen[h.Seq] {
				continue
			}
			hopSeen[h.Seq] = true
			newHits = append(newHits, h)
		}
	}
	if len(newHits) == 0 {
		return stopWithNote("duplicate")
	}
	ev, err := a.env.expand("补搜命中", "线索「"+strings.Join(clues, " / ")+"」", newHits, remaining, seen, round1HitSeqs)
	if err != nil {
		return stopWithNote("expand_error")
	}
	r.WindowCalls += ev.WindowCalls
	r.EvidenceChars += ev.Runes
	addVisible(ev.Visible)
	r.HopStop = "done"
	return append(messages, llm.Message{Role: "user", Content: hopIntro + ev.Text})
}

func parseJSONObject(s string, v any) error {
	s = strings.TrimSpace(s)
	if i := strings.IndexByte(s, '{'); i >= 0 {
		if j := strings.LastIndexByte(s, '}'); j > i {
			s = s[i : j+1]
		}
	}
	return json.Unmarshal([]byte(s), v)
}

// judge 用同一个模型评卷。评卷调用不计入被评组的调用次数、token 和耗时。
func (a *agent) judge(ctx context.Context, q Question, gold, answer string) (correct, hallucinated bool, reason string, err error) {
	user := fmt.Sprintf("问题：%s\n标准答案：%s\n考生答案：%s", q.Text, gold, answer)
	res, err := a.chat(ctx, judgeSystem, []llm.Message{{Role: "user", Content: user}}, nil)
	if err != nil {
		return false, false, "", err
	}
	var v struct {
		Correct      bool   `json:"correct"`
		Hallucinated bool   `json:"hallucinated"`
		Reason       string `json:"reason"`
	}
	if err := parseJSONObject(res.Content, &v); err != nil {
		return false, false, "", fmt.Errorf("judge output not JSON: %s", res.Content)
	}
	return v.Correct, v.Hallucinated, v.Reason, nil
}

type agentOutput struct {
	Snapshot string     `json:"snapshot"`
	Set      string     `json:"set"`
	Model    string     `json:"model"`
	Budget   int        `json:"budget_runes"`
	Runs     []agentRun `json:"runs"`
}

// runAgent 是模型在环评测的入口：同一快照、同一模型、同一预算，三组顺序执行。
func runAgent(set, snapshot, groupSel string, budget int, opts agentOptions, only map[string]bool, out string) error {
	if opts.BaseURL == "" || opts.APIKey == "" || opts.Model == "" {
		return fmt.Errorf("agent mode needs -base-url, a key in the env var named by -api-key-env, and -model")
	}
	_, thisFile, _, _ := runtime.Caller(0)
	testdataDir := filepath.Join(filepath.Dir(thisFile), "testdata")
	setDir := testdataDir
	if set != "dev" {
		setDir = filepath.Join(testdataDir, set)
	}
	ds, err := loadDataset(setDir)
	if err != nil {
		return err
	}
	if err := ds.validate(); err != nil {
		return fmt.Errorf("dataset invalid: %w", err)
	}
	msgs, qs := ds.snapshot(snapshot)
	if len(only) > 0 {
		var picked []Question
		for _, q := range qs {
			if only[q.ID] {
				picked = append(picked, q)
			}
		}
		qs = picked
	}
	if len(qs) == 0 {
		return fmt.Errorf("no questions selected")
	}
	var groups []string
	for _, g := range strings.Split(groupSel, ",") {
		if g = strings.TrimSpace(g); g != "" {
			if g != "A" && g != "B" && g != "C" {
				return fmt.Errorf("agent mode supports groups A, B, C (got %q)", g)
			}
			groups = append(groups, g)
		}
	}

	tmp, err := os.MkdirTemp("", "sag2-agent-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(tmp)
	env, closeStore, err := buildEnv(tmp, testdataDir, msgs, budget)
	if err != nil {
		return err
	}
	defer closeStore()
	ag, err := newAgent(env, opts, testdataDir)
	if err != nil {
		return err
	}

	control := snapshot == "control"
	fmt.Printf("模型在环：题集=%s 快照=%s 消息=%d 题=%d 模型=%s 预算=%d 字符 组=%s A/B 最多检索 %d 轮\n\n",
		set, snapshot, len(msgs), len(qs), opts.Model, budget, strings.Join(groups, ","), opts.MaxRounds)

	ctx := context.Background()
	runs := make([]agentRun, 0, len(groups)*len(qs))
	for _, g := range groups {
		for _, q := range qs {
			r := ag.run(ctx, q, g, opts.MaxRounds)
			gold := q.Answer
			if control {
				gold = "未知"
			}
			if r.Err == "" {
				r.SaysUnknown = unknownRe.MatchString(r.Answer)
				correct, hallucinated, reason, err := ag.judge(ctx, q, gold, r.Answer)
				if err != nil {
					r.JudgeErr = err.Error()
				} else {
					r.Correct, r.Hallucinated, r.JudgeReason = correct, hallucinated, reason
				}
			}
			runs = append(runs, r)
			fmt.Printf("[%s/%s] 正确=%v 乱答=%v 未知措辞=%v 调用=%d 输入token=%d 端到端=%.0fms 检索轮=%d 找齐=%v 词=[%s] %s %s\n",
				g, q.ID, r.Correct, r.Hallucinated, r.SaysUnknown, r.LLMCalls, r.PromptTokens, r.E2EMS, r.SearchRounds, r.AllFound,
				strings.Join(r.Queries, " | "), r.HopStop, r.Err)
		}
	}

	printAgentReport(snapshot, groups, runs, control)
	if out != "" {
		raw, err := json.MarshalIndent(agentOutput{Snapshot: snapshot, Set: set, Model: opts.Model, Budget: budget, Runs: runs}, "", "  ")
		if err != nil {
			return err
		}
		if err := os.MkdirAll(filepath.Dir(out), 0o755); err != nil {
			return err
		}
		if err := os.WriteFile(out, raw, 0o644); err != nil {
			return err
		}
		fmt.Printf("\n逐题结果已写入 %s\n", out)
	}
	return nil
}

func printAgentReport(snapshot string, groups []string, runs []agentRun, control bool) {
	byGroup := map[string][]agentRun{}
	for _, r := range runs {
		byGroup[r.Group] = append(byGroup[r.Group], r)
	}

	fmt.Println("## 总体（模型在环）")
	fmt.Println("| 组 | 回答正确 | 证据找齐 | 模型调用/题 | 输入 token/题 中位/P95 | 端到端 ms 中位/P95 | 检索调用/题 | 证据字符/题 中位 | 出错/未评 |")
	fmt.Println("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
	for _, g := range groups {
		rs := byGroup[g]
		var correct, withEv, found, bad int
		var calls, searches, chars []float64
		var tokens, e2e []int
		for _, r := range rs {
			if r.Correct {
				correct++
			}
			if r.Err != "" || r.JudgeErr != "" {
				bad++
			}
			if r.HasEvidence {
				withEv++
				if r.AllFound {
					found++
				}
			}
			calls = append(calls, float64(r.LLMCalls))
			searches = append(searches, float64(r.SearchCalls))
			chars = append(chars, float64(r.EvidenceChars))
			tokens = append(tokens, r.PromptTokens)
			e2e = append(e2e, int(r.E2EMS))
		}
		foundCell := "—"
		if withEv > 0 {
			foundCell = fmt.Sprintf("%d/%d", found, withEv)
		}
		fmt.Printf("| %s | %d/%d (%.0f%%) | %s | %.2f | %.0f / %.0f | %.0f / %.0f | %.2f | %.0f | %d |\n",
			g, correct, len(rs), 100*float64(correct)/float64(len(rs)), foundCell, mean(calls),
			percentile(asFloats(tokens), 0.5), percentile(asFloats(tokens), 0.95),
			percentile(asFloats(e2e), 0.5), percentile(asFloats(e2e), 0.95), mean(searches),
			percentile(chars, 0.5), bad)
	}
	fmt.Println()

	fmt.Println("## 相对变化（逐题配对）")
	fmt.Println("| 对比 | 正确率变化 | 端到端耗时比（中位） | 输入 token 比（中位） | 模型调用比（中位） |")
	fmt.Println("| --- | --- | --- | --- | --- |")
	refOf := map[string]string{"B": "A", "C": "B"}
	for _, g := range groups {
		ref, ok := refOf[g]
		if !ok || len(byGroup[ref]) == 0 {
			continue
		}
		idx := map[string]agentRun{}
		for _, r := range byGroup[ref] {
			idx[r.QuestionID] = r
		}
		var timeR, tokR, callR []float64
		correct, total := 0, 0
		for _, r := range byGroup[g] {
			y, ok := idx[r.QuestionID]
			if !ok {
				continue
			}
			total++
			if r.Correct {
				correct++
			}
			if y.E2EMS > 0 {
				timeR = append(timeR, r.E2EMS/y.E2EMS)
			}
			if y.PromptTokens > 0 {
				tokR = append(tokR, float64(r.PromptTokens)/float64(y.PromptTokens))
			}
			if y.LLMCalls > 0 {
				callR = append(callR, float64(r.LLMCalls)/float64(y.LLMCalls))
			}
		}
		baseCorrect := 0
		for _, r := range byGroup[ref] {
			if r.Correct {
				baseCorrect++
			}
		}
		fmt.Printf("| %s / %s | %+.1f 个百分点 | %.2f | %.2f | %.2f |\n", g, ref,
			100*(float64(correct)/float64(total)-float64(baseCorrect)/float64(total)),
			percentile(timeR, 0.5), percentile(tokR, 0.5), percentile(callR, 0.5))
	}
	fmt.Println()

	fmt.Println("## 分题型回答正确率")
	header := "| 题型 | 题数 |"
	sep := "| --- | --- |"
	for _, g := range groups {
		header += " " + g + " |"
		sep += " --- |"
	}
	fmt.Println(header)
	fmt.Println(sep)
	for _, t := range typeOrder {
		n := 0
		for _, r := range runs {
			if r.Type == t && r.Group == groups[0] {
				n++
			}
		}
		if n == 0 {
			continue
		}
		line := fmt.Sprintf("| %s | %d |", typeLabel[t], n)
		for _, g := range groups {
			correct, total := 0, 0
			for _, r := range byGroup[g] {
				if r.Type != t {
					continue
				}
				total++
				if r.Correct {
					correct++
				}
			}
			line += fmt.Sprintf(" %d/%d |", correct, total)
		}
		fmt.Println(line)
	}
	fmt.Println()

	fmt.Println("## 没有答案的题（标准答案为「未知」）")
	fmt.Println("| 组 | 题数 | 正确（明确未知） | 乱答 | 回答含未知措辞 |")
	fmt.Println("| --- | --- | --- | --- | --- |")
	for _, g := range groups {
		total, correct, hallucinated, says := 0, 0, 0, 0
		for _, r := range byGroup[g] {
			if r.Type != TypeNoAnswer && !control {
				continue
			}
			total++
			if r.Correct {
				correct++
			}
			if r.Hallucinated {
				hallucinated++
			}
			if r.SaysUnknown {
				says++
			}
		}
		if total > 0 {
			fmt.Printf("| %s | %d | %d | %d | %d |\n", g, total, correct, hallucinated, says)
		}
	}
	fmt.Println()

	fmt.Println("## C 组补搜")
	fmt.Println("| 组 | 规划器判定足够 | 补搜完成 | 没有新词 | 结果重复 | 预算不足 | 规划器出错 | 提示未知 | 丢弃线索数 |")
	fmt.Println("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
	for _, g := range groups {
		if g != "C" {
			continue
		}
		stops := map[string]int{}
		note, dropped := 0, 0
		for _, r := range byGroup[g] {
			stops[r.HopStop]++
			if r.UnknownNote {
				note++
			}
			dropped += r.HopCluesDropped
		}
		fmt.Printf("| C | %d | %d | %d | %d | %d | %d | %d | %d |\n",
			stops["sufficient"], stops["done"], stops["no_new_terms"], stops["duplicate"], stops["budget"],
			stops["planner_error"]+stops["planner_parse_error"]+stops["expand_error"], note, dropped)
	}
	fmt.Println()

	fmt.Println("## 答错的题（评卷理由）")
	for _, g := range groups {
		var parts []string
		for _, r := range byGroup[g] {
			if r.Correct || r.Err != "" || r.JudgeErr != "" {
				continue
			}
			parts = append(parts, fmt.Sprintf("%s(%s)", r.QuestionID, r.JudgeReason))
		}
		if len(parts) == 0 {
			parts = append(parts, "无")
		}
		fmt.Printf("- %s：%s\n", g, strings.Join(parts, "；"))
	}
	fmt.Println()

	fmt.Println("## 使用了 since_days 的题")
	for _, g := range groups {
		var parts []string
		for _, r := range byGroup[g] {
			if r.SinceDaysUsed > 0 {
				parts = append(parts, r.QuestionID)
			}
		}
		fmt.Printf("- %s：%s\n", g, strings.Join(parts, " "))
	}
}
