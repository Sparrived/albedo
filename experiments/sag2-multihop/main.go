package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"math"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/memory"
	"github.com/Sparrived/albedo/internal/tools"
)

// Group 是一个实验组。三组共用同一个 Env（快照、工具、预算），只有检索后的处理不同。
type Group struct {
	Name string
	Desc string
	Run  func(ctx context.Context, env *Env, q Question) (Evidence, error)
}

var groupOrder = []string{"A", "B", "C", "Co", "C3", "Cv1"}

func allGroups() map[string]Group {
	return map[string]Group{
		"A": {Name: "A", Desc: "当前实现：线上 search_history 工具，单轮", Run: runA},
		"B": {Name: "B", Desc: "A + 每条命中附带原文与同会话前后各 2 条，合并重叠", Run: runB},
		"C": {Name: "C", Desc: "B + 总是补搜 1 轮（最多 2 个线索）", Run: func(ctx context.Context, env *Env, q Question) (Evidence, error) {
			return runC(ctx, env, q, alwaysTrigger, 2, clueV2)
		}},
		"Co": {Name: "Co", Desc: "B + 仅首轮缺必要证据时补搜（标注触发，仅诊断）", Run: func(ctx context.Context, env *Env, q Question) (Evidence, error) {
			return runC(ctx, env, q, oracleTrigger, 2, clueV2)
		}},
		"C3": {Name: "C3", Desc: "同 C，线索上限 3", Run: func(ctx context.Context, env *Env, q Question) (Evidence, error) {
			return runC(ctx, env, q, alwaysTrigger, 3, clueV2)
		}},
		"Cv1": {Name: "Cv1", Desc: "同 C，但用初版线索启发式", Run: func(ctx context.Context, env *Env, q Question) (Evidence, error) {
			return runC(ctx, env, q, alwaysTrigger, 2, clueV1)
		}},
	}
}

func selectGroups(spec string) ([]Group, error) {
	all := allGroups()
	var out []Group
	for _, name := range strings.Split(spec, ",") {
		name = strings.TrimSpace(name)
		if name == "" {
			continue
		}
		g, ok := all[name]
		if !ok {
			return nil, fmt.Errorf("unknown group %q (have %s)", name, strings.Join(groupOrder, ","))
		}
		out = append(out, g)
	}
	if len(out) == 0 {
		return nil, fmt.Errorf("no groups selected")
	}
	return out, nil
}

// QResult 是一道题在一个组里的结果。
type QResult struct {
	QuestionID  string   `json:"question_id"`
	Type        string   `json:"type"`
	Group       string   `json:"group"`
	HasEvidence bool     `json:"has_evidence"`
	Recall      float64  `json:"recall"`
	AllFound    bool     `json:"all_found"`
	Missing     []string `json:"missing,omitempty"`
	Distractor  bool     `json:"distractor_exposed"`
	Empty       bool     `json:"empty"`
	SearchCalls int      `json:"search_calls"`
	WindowCalls int      `json:"window_calls"`
	Runes       int      `json:"runes"`
	Truncated   bool     `json:"truncated"`
	MeanMS      float64  `json:"mean_ms"` // 批量平均后的单次检索耗时
	P95MS       float64  `json:"p95_ms"`

	Hop               bool     `json:"hop"`
	HopClues          []string `json:"hop_clues,omitempty"`
	HopStop           string   `json:"hop_stop,omitempty"`
	HopNew            []string `json:"hop_new,omitempty"`
	HopNewEvidence    int      `json:"hop_new_evidence"`
	HopNewDistractors int      `json:"hop_new_distractors"`

	RemainingVisible bool     `json:"remaining_visible,omitempty"`
	ForbiddenExposed bool     `json:"forbidden_exposed,omitempty"`
	Visible          []string `json:"visible"`
}

func score(q Question, group string, ev Evidence, samples []float64, control bool) QResult {
	r := QResult{
		QuestionID:  q.ID,
		Type:        q.Type,
		Group:       group,
		HasEvidence: len(q.Evidence) > 0,
		SearchCalls: ev.SearchCalls,
		WindowCalls: ev.WindowCalls,
		Runes:       ev.Runes,
		Truncated:   ev.Truncated,
		MeanMS:      percentile(samples, 0.5),
		P95MS:       percentile(samples, 0.95),
		Hop:         ev.Hop,
		HopClues:    ev.HopClues,
		HopStop:     ev.HopStop,
		HopNew:      ev.HopNew,
		Empty:       len(ev.Visible) == 0,
		Visible:     ev.Visible,
	}
	vis := make(map[string]bool, len(ev.Visible))
	for _, id := range ev.Visible {
		vis[id] = true
	}
	if r.HasEvidence {
		got := 0
		for _, id := range q.Evidence {
			if vis[id] {
				got++
			} else {
				r.Missing = append(r.Missing, id)
			}
		}
		r.Recall = float64(got) / float64(len(q.Evidence))
		r.AllFound = got == len(q.Evidence)
	}
	for _, id := range q.Distractors {
		if vis[id] {
			r.Distractor = true
			break
		}
	}
	hopNew := make(map[string]bool, len(ev.HopNew))
	for _, id := range ev.HopNew {
		hopNew[id] = true
	}
	for _, id := range q.Evidence {
		if hopNew[id] {
			r.HopNewEvidence++
		}
	}
	for _, id := range q.Distractors {
		if hopNew[id] {
			r.HopNewDistractors++
		}
	}
	if control {
		for _, id := range remainingEvidence(q) {
			if vis[id] {
				r.RemainingVisible = true
				break
			}
		}
		for _, id := range q.ControlForbidden {
			if vis[id] {
				r.ForbiddenExposed = true
				break
			}
		}
	}
	return r
}

func percentile(vs []float64, p float64) float64 {
	if len(vs) == 0 {
		return 0
	}
	s := append([]float64(nil), vs...)
	sort.Float64s(s)
	idx := int(math.Ceil(p*float64(len(s)))) - 1
	if idx < 0 {
		idx = 0
	}
	if idx >= len(s) {
		idx = len(s) - 1
	}
	return s[idx]
}

func asFloats(vs []int) []float64 {
	out := make([]float64, len(vs))
	for i, v := range vs {
		out[i] = float64(v)
	}
	return out
}

func mean(vs []float64) float64 {
	if len(vs) == 0 {
		return 0
	}
	var sum float64
	for _, v := range vs {
		sum += v
	}
	return sum / float64(len(vs))
}

// buildEnv 在临时目录里建一个只含合成数据的 state.db，并挂上真实的内置工具。
// msgs 必须已经按时间排好；插入后会把数据库分配的 seq 写回每条消息。
func buildEnv(tmp, testdataDir string, msgs []Message, budget int) (*Env, func(), error) {
	cfg := config.Default()
	cfg.DataDir = tmp
	cfg.HomeDir = filepath.Join(tmp, "home")
	ws, err := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	if err != nil {
		return nil, nil, err
	}
	// 常驻记忆（SOUL.md / MEMORY.md）三组完全相同，原样放进工作区。
	for _, name := range []string{"SOUL.md", "MEMORY.md"} {
		raw, err := os.ReadFile(filepath.Join(testdataDir, name))
		if err != nil {
			return nil, nil, err
		}
		if err := os.WriteFile(filepath.Join(cfg.DataDir, name), raw, 0o644); err != nil {
			return nil, nil, err
		}
	}
	store, err := memory.OpenStore(cfg.DataDir)
	if err != nil {
		return nil, nil, err
	}
	closeStore := func() { _ = store.Close() }
	for _, m := range msgs {
		if err := store.AppendEvent(memory.HistoryEntry{
			ID:        m.ID,
			Source:    m.Source,
			Channel:   m.Channel,
			Role:      m.Role,
			ActorID:   m.ActorID,
			ActorName: m.Actor,
			Kind:      m.Kind,
			Content:   m.Text,
			MediaJSON: "[]",
			Timestamp: m.TS,
		}); err != nil {
			closeStore()
			return nil, nil, fmt.Errorf("seed %s: %w", m.ID, err)
		}
	}
	if err := loadSeqs(store, msgs); err != nil {
		closeStore()
		return nil, nil, err
	}
	being := core.NewBeing(cfg, nil, ws, store, nil)
	tools.RegisterBuiltin(being)
	tc := &core.TurnContext{
		Being:           being,
		TriggerChannel:  "qq:private:10001",
		TriggerActor:    "临雀",
		TriggerActorID:  "10001",
		TriggerIsMaster: true,
	}
	env := &Env{Being: being, Store: store, TC: tc, Stats: newClueStats(msgs), Loc: cfg.Location(), Budget: budget}
	return env, closeStore, nil
}

func loadSeqs(store *memory.Store, msgs []Message) error {
	rows, err := store.DB().Query(`SELECT seq, id FROM events`)
	if err != nil {
		return err
	}
	defer rows.Close()
	seqOf := map[string]int64{}
	for rows.Next() {
		var seq int64
		var id string
		if err := rows.Scan(&seq, &id); err != nil {
			return err
		}
		seqOf[id] = seq
	}
	if err := rows.Err(); err != nil {
		return err
	}
	for i := range msgs {
		seq, ok := seqOf[msgs[i].ID]
		if !ok {
			return fmt.Errorf("message %s missing in store", msgs[i].ID)
		}
		msgs[i].Seq = seq
	}
	return nil
}

// fillerSources 选出可以拿来撑规模的填充消息：没被任何标注引用，且不含任何检索词或线索候选词。
// 这样填充只会增加行数，不会改变任何一道题的检索结果。
func fillerSources(ds *Dataset, msgs []Message, stats *clueStats) []Message {
	referenced := map[string]bool{}
	reserved := map[string]bool{}
	for _, q := range ds.Questions {
		for _, tok := range strings.Fields(q.Query) {
			reserved[tok] = true
		}
		for _, id := range q.Evidence {
			referenced[id] = true
		}
		for _, id := range q.Distractors {
			referenced[id] = true
		}
		for _, id := range q.ControlDelete {
			referenced[id] = true
		}
		for _, id := range q.ControlForbidden {
			referenced[id] = true
		}
	}
	var out []Message
	for _, m := range msgs {
		if referenced[m.ID] || m.Channel == "internal" {
			continue
		}
		// 现有检索也按发言人匹配，发言人名字里有检索词的消息不能拿来填充。
		bad := false
		for tok := range reserved {
			if strings.Contains(m.Actor, tok) || strings.Contains(tok, m.Actor) {
				bad = true
				break
			}
		}
		for _, run := range runs(m.Text) {
			for _, ng := range ngrams(run) {
				if reserved[ng] {
					bad = true
					break
				}
				if _, ok := stats.basic(ng, nil, false); ok {
					bad = true
					break
				}
			}
			if bad {
				break
			}
		}
		if !bad {
			out = append(out, m)
		}
	}
	return out
}

// seedFiller 批量追加填充消息。插入语句与 Store.AppendEvent 相同，只是放进一个事务里省时间。
// 填充消息放在两个专用通道里，不与合成语料相邻，这样不会成为任何一条命中消息的「前后各 2 条」。
func seedFiller(store *memory.Store, sources []Message, blocks int) (int, error) {
	if blocks <= 0 || len(sources) == 0 {
		return 0, nil
	}
	tx, err := store.DB().Begin()
	if err != nil {
		return 0, err
	}
	defer tx.Rollback()
	stmt, err := tx.Prepare(`INSERT OR IGNORE INTO events (id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`)
	if err != nil {
		return 0, err
	}
	defer stmt.Close()
	base := time.Date(2026, 11, 26, 8, 0, 0, 0, time.FixedZone("CST", 8*3600))
	n := 0
	for b := 0; b < blocks; b++ {
		for i, m := range sources {
			ts := base.Add(time.Duration(b*len(sources)+i) * time.Minute)
			channel := fmt.Sprintf("qq:group:9000%d", i%2+1)
			if _, err := stmt.Exec(fmt.Sprintf("%s-f%d", m.ID, b), m.Source, channel, m.Role, m.ActorID, m.Actor, m.Kind, m.Text, "[]", ts.UTC().Format(time.RFC3339Nano)); err != nil {
				return n, err
			}
			n++
		}
	}
	return n, tx.Commit()
}

// ftsDiag 对比 FTS5 短语查询与 LIKE 子串查询的命中数，用来确认中文查询实际走的是哪条路径。
func ftsDiag(env *Env, qs []Question) {
	fmt.Println("## FTS5 与 LIKE 路径诊断（命中行数）")
	for _, q := range qs {
		var fts, like int
		_ = env.Store.DB().QueryRow(`SELECT COUNT(*) FROM events_fts WHERE events_fts MATCH ?`, `"`+q.Query+`"`).Scan(&fts)
		_ = env.Store.DB().QueryRow(`SELECT COUNT(*) FROM events WHERE content LIKE ? OR actor_name LIKE ?`, "%"+q.Query+"%", "%"+q.Query+"%").Scan(&like)
		fmt.Printf("%-4s %-10s fts5=%d like=%d\n", q.ID, q.Query, fts, like)
	}
	fmt.Println()
}

type runConfig struct {
	Snapshot   string   `json:"snapshot"`
	Budget     int      `json:"budget_runes"`
	Batches    int      `json:"batches"`
	Messages   int      `json:"messages"`
	Filler     int      `json:"filler_messages"`
	Groups     []string `json:"groups"`
	Resident   int      `json:"resident_memory_runes"`
	BatchMinMS int      `json:"batch_min_ms"`
	ClockNote  string   `json:"clock_note"`
}

type runOutput struct {
	Config  runConfig `json:"config"`
	Results []QResult `json:"results"`
}

func parseCSV(s string) map[string]bool {
	out := map[string]bool{}
	for _, p := range strings.Split(s, ",") {
		if p = strings.TrimSpace(p); p != "" {
			out[p] = true
		}
	}
	return out
}

// 计时方式：本机 time.Now() 的粒度约 1 ms，单次调用计时不可靠，
// 所以每题跑若干批，每批至少持续 batchMinElapsed，再取「批总耗时 / 调用次数」。
const (
	batchMinElapsed = 30 * time.Millisecond
	minBatchCalls   = 3
)

func main() {
	snapshot := flag.String("snapshot", "main", "数据快照：main（完整语料）| control（删掉后续结果的对照）")
	groupSel := flag.String("groups", strings.Join(groupOrder, ","), "逗号分隔的组名："+strings.Join(groupOrder, ","))
	budget := flag.Int("budget", 6000, "每题证据文本总预算（字符），三组相同")
	batches := flag.Int("batches", 5, "每题计时的批次数（每批至少 30 ms）")
	scaleBlocks := flag.Int("scale-blocks", 0, "追加的填充消息块数，只用于观察大规模下的检索耗时")
	set := flag.String("set", "dev", "题集：dev（36 题，调过线索启发式）| holdout（10 题，未参与调参的留出集）")
	minCalls := flag.Int("min-calls", minBatchCalls, "每批至少调用次数（单次较慢时调大，让批内误差更小）")
	out := flag.String("out", "", "把逐题结果写成 JSON 的路径")
	expect := flag.String("expect", "", "与该结果文件逐题比对可见消息集合（规模化跑时用来确认结果没变）")
	dump := flag.String("dump", "", "打印这些题号的证据文本（逗号分隔）")
	diag := flag.Bool("diag", false, "打印 FTS5 与 LIKE 两条路径的命中数对比")
	mode := flag.String("mode", "retrieval", "retrieval（只测检索）| agent（模型在环）")
	baseURL := flag.String("base-url", "", "agent 模式：OpenAI 兼容端点，例如 https://amkr.sparrived.xyz")
	apiKeyEnv := flag.String("api-key-env", "AMKR_API_KEY", "agent 模式：从这个环境变量读取密钥")
	model := flag.String("model", "deepseek-v4.1-flash", "agent 模式：模型名")
	maxRounds := flag.Int("max-rounds", 4, "agent 模式：A/B 允许模型最多检索几轮")
	questions := flag.String("questions", "", "agent 模式：只跑这些题号（逗号分隔）")
	flag.Parse()
	var err error
	if *mode == "agent" {
		groups := *groupSel
		if groups == strings.Join(groupOrder, ",") {
			groups = "A,B,C"
		}
		opts := agentOptions{
			BaseURL:   *baseURL,
			APIKey:    os.Getenv(*apiKeyEnv),
			Model:     *model,
			MaxRounds: *maxRounds,
			MaxSteps:  *maxRounds + 2,
		}
		err = runAgent(*set, *snapshot, groups, *budget, opts, parseCSV(*questions), *out)
	} else {
		err = run(*snapshot, *groupSel, *budget, *batches, *scaleBlocks, *set, *minCalls, *out, *expect, *dump, *diag)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "error:", err)
		os.Exit(1)
	}
}

func run(snapshot, groupSel string, budget, batches, scaleBlocks int, set string, minCalls int, out, expect, dump string, diag bool) error {
	if budget <= 0 || batches <= 0 || scaleBlocks < 0 || minCalls < 1 {
		return fmt.Errorf("budget, batches and min-calls must be positive, scale-blocks non-negative")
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
	control := snapshot == "control"
	groups, err := selectGroups(groupSel)
	if err != nil {
		return err
	}

	resident := 0
	for _, name := range []string{"SOUL.md", "MEMORY.md"} {
		raw, err := os.ReadFile(filepath.Join(testdataDir, name))
		if err != nil {
			return err
		}
		resident += len([]rune(string(raw)))
	}

	tmp, err := os.MkdirTemp("", "sag2-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(tmp)
	env, closeStore, err := buildEnv(tmp, testdataDir, msgs, budget)
	if err != nil {
		return err
	}
	defer closeStore()

	filler := 0
	if scaleBlocks > 0 {
		sources := fillerSources(ds, msgs, env.Stats)
		if len(sources) == 0 {
			return fmt.Errorf("no filler source messages")
		}
		filler, err = seedFiller(env.Store, sources, scaleBlocks)
		if err != nil {
			return err
		}
		fmt.Printf("填充：%d 条源消息 × %d 块 = %d 条\n", len(sources), scaleBlocks, filler)
	}

	fmt.Printf("题集=%s 快照=%s 消息=%d（其中填充 %d）题=%d 预算=%d 字符 计时=%d 批×（≥%d 次且≥30ms） 常驻记忆(SOUL+MEMORY)=%d 字符 检索 limit=工具默认\n\n",
		set, snapshot, len(msgs)+filler, filler, len(qs), budget, batches, minCalls, resident)
	if diag {
		ftsDiag(env, qs)
	}

	dumpSet := parseCSV(dump)
	results := make([]QResult, 0, len(groups)*len(qs))
	for _, g := range groups {
		for _, q := range qs {
			if ev, err := g.Run(context.Background(), env, q); err != nil { // 预热，不计时
				return fmt.Errorf("%s/%s: %w", g.Name, q.ID, err)
			} else if ev.finalize != nil {
				if err := ev.finalize(&ev); err != nil {
					return fmt.Errorf("%s/%s: %w", g.Name, q.ID, err)
				}
			}
			batchMeans := make([]float64, 0, batches)
			var ev Evidence
			for b := 0; b < batches; b++ {
				start := time.Now()
				calls := 0
				for {
					ev, err = g.Run(context.Background(), env, q)
					if err != nil {
						return fmt.Errorf("%s/%s: %w", g.Name, q.ID, err)
					}
					calls++
					if calls >= minCalls && time.Since(start) >= batchMinElapsed {
						break
					}
				}
				batchMeans = append(batchMeans, float64(time.Since(start).Nanoseconds())/1e6/float64(calls))
			}
			if ev.finalize != nil {
				if err := ev.finalize(&ev); err != nil {
					return fmt.Errorf("%s/%s: %w", g.Name, q.ID, err)
				}
			}
			results = append(results, score(q, g.Name, ev, batchMeans, control))
			if dumpSet[q.ID] {
				fmt.Printf("===== %s / %s / %s =====\n%s\n\n", g.Name, q.ID, q.Text, ev.Text)
			}
		}
	}

	printReport(snapshot, groups, results)
	if out != "" {
		names := make([]string, len(groups))
		for i, g := range groups {
			names[i] = g.Name
		}
		payload := runOutput{
			Config: runConfig{
				Snapshot: snapshot, Budget: budget, Batches: batches, Messages: len(msgs), Filler: filler,
				Groups: names, Resident: resident, BatchMinMS: int(batchMinElapsed / time.Millisecond),
				ClockNote: "本机 time.Now() 粒度约 1 ms，耗时按批总时间/调用次数计算",
			},
			Results: results,
		}
		raw, err := json.MarshalIndent(payload, "", "  ")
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
	if expect != "" {
		return compareVisible(expect, results)
	}
	return nil
}

// compareVisible 确认规模化跑出来的可见消息集合与基线逐题一致。
func compareVisible(path string, results []QResult) error {
	var base runOutput
	if err := readJSON(path, &base); err != nil {
		return fmt.Errorf("expect file: %w", err)
	}
	want := map[string][]string{}
	for _, r := range base.Results {
		want[r.Group+"/"+r.QuestionID] = r.Visible
	}
	var diffs []string
	for _, r := range results {
		key := r.Group + "/" + r.QuestionID
		w, ok := want[key]
		if !ok {
			diffs = append(diffs, key+"(基线缺失)")
			continue
		}
		if strings.Join(w, ",") != strings.Join(r.Visible, ",") {
			diffs = append(diffs, key)
		}
	}
	if len(diffs) > 0 {
		return fmt.Errorf("与基线可见集合不一致：%s", strings.Join(diffs, " "))
	}
	fmt.Printf("\n与基线 %s 逐题比对：可见消息集合完全一致（%d 条记录）\n", path, len(results))
	return nil
}

var typeOrder = []string{TypeDirect, TypeAlias, TypeCross, TypeSameName, TypeNoAnswer}

var typeLabel = map[string]string{
	TypeDirect:   "直接查找",
	TypeAlias:    "别名/指代",
	TypeCross:    "跨时间追踪",
	TypeSameName: "同名干扰",
	TypeNoAnswer: "没有答案",
}

func printReport(snapshot string, groups []Group, results []QResult) {
	byGroup := map[string][]QResult{}
	for _, r := range results {
		byGroup[r.Group] = append(byGroup[r.Group], r)
	}

	fmt.Println("## 总体（检索层指标；耗时只含检索与拼文本，不含模型）")
	fmt.Println("| 组 | 说明 | 证据找齐 | 平均证据召回 | 检索调用/题 | 窗口查询/题 | 证据字符 中位/P95/最大 | 检索耗时 ms/次 中位/P95 | 被预算截断 |")
	fmt.Println("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
	for _, g := range groups {
		rs := byGroup[g.Name]
		var withEv, found, truncated int
		var recalls, searches, windows, ms []float64
		var runes []int
		for _, r := range rs {
			searches = append(searches, float64(r.SearchCalls))
			windows = append(windows, float64(r.WindowCalls))
			ms = append(ms, r.MeanMS)
			runes = append(runes, r.Runes)
			if r.Truncated {
				truncated++
			}
			if r.HasEvidence {
				withEv++
				recalls = append(recalls, r.Recall)
				if r.AllFound {
					found++
				}
			}
		}
		foundCell := "—"
		if withEv > 0 {
			foundCell = fmt.Sprintf("%d/%d (%.0f%%)", found, withEv, 100*float64(found)/float64(withEv))
		}
		maxRunes := 0
		for _, v := range runes {
			if v > maxRunes {
				maxRunes = v
			}
		}
		fmt.Printf("| %s | %s | %s | %.3f | %.2f | %.2f | %.0f / %.0f / %d | %.3f / %.3f | %d |\n",
			g.Name, g.Desc, foundCell, mean(recalls), mean(searches), mean(windows),
			percentile(asFloats(runes), 0.5), percentile(asFloats(runes), 0.95), maxRunes,
			percentile(ms, 0.5), percentile(ms, 0.95), truncated)
	}
	fmt.Println()

	// 逐题配对比较：同一道题在不同组里的比值取中位数，比直接比两个总体中位数更稳。
	fmt.Println("## 相对变化（逐题比值的中位数）")
	fmt.Println("| 对比 | 检索耗时比 | 证据字符比 | 检索调用比 |")
	fmt.Println("| --- | --- | --- | --- |")
	refOf := map[string]string{"B": "A", "C": "B", "Co": "B", "C3": "B", "Cv1": "B"}
	for _, g := range groups {
		ref, ok := refOf[g.Name]
		if !ok || len(byGroup[ref]) == 0 {
			continue
		}
		var timeR, runeR, callR []float64
		for _, x := range byGroup[g.Name] {
			var y *QResult
			for i := range byGroup[ref] {
				if byGroup[ref][i].QuestionID == x.QuestionID {
					y = &byGroup[ref][i]
					break
				}
			}
			if y == nil || y.MeanMS <= 0 || y.Runes <= 0 || y.SearchCalls <= 0 {
				continue
			}
			timeR = append(timeR, x.MeanMS/y.MeanMS)
			runeR = append(runeR, float64(x.Runes)/float64(y.Runes))
			callR = append(callR, float64(x.SearchCalls)/float64(y.SearchCalls))
		}
		fmt.Printf("| %s / %s | %.2f | %.2f | %.2f |\n", g.Name, ref,
			percentile(timeR, 0.5), percentile(runeR, 0.5), percentile(callR, 0.5))
	}
	fmt.Println()

	fmt.Println("## 分题型（证据找齐题数 / 有证据题数；没有答案一列是 空结果数 / 诱导消息暴露数）")
	header := "| 题型 | 题数 |"
	sep := "| --- | --- |"
	for _, g := range groups {
		header += " " + g.Name + " |"
		sep += " --- |"
	}
	fmt.Println(header)
	fmt.Println(sep)
	for _, t := range typeOrder {
		n := 0
		for _, r := range results {
			if r.Type == t && r.Group == groups[0].Name {
				n++
			}
		}
		if n == 0 {
			continue
		}
		line := fmt.Sprintf("| %s | %d |", typeLabel[t], n)
		for _, g := range groups {
			var cell string
			if t == TypeNoAnswer {
				empty, exposed := 0, 0
				for _, r := range byGroup[g.Name] {
					if r.Type != t {
						continue
					}
					if r.Empty {
						empty++
					}
					if r.Distractor {
						exposed++
					}
				}
				cell = fmt.Sprintf("%d / %d", empty, exposed)
			} else {
				found, total := 0, 0
				for _, r := range byGroup[g.Name] {
					if r.Type != t || !r.HasEvidence {
						continue
					}
					total++
					if r.AllFound {
						found++
					}
				}
				cell = fmt.Sprintf("%d/%d", found, total)
			}
			line += " " + cell + " |"
		}
		fmt.Println(line)
	}
	fmt.Println()

	fmt.Println("## 补搜（C 系列）")
	fmt.Println("| 组 | 触发补搜 | 补搜找回新证据的题数 | 补搜新增诱导消息的题数 | 补搜新增可见消息数/触发题 | 停止原因分布 |")
	fmt.Println("| --- | --- | --- | --- | --- | --- |")
	for _, g := range groups {
		rs := byGroup[g.Name]
		if len(rs) == 0 || !strings.HasPrefix(g.Name, "C") {
			continue
		}
		triggered, newEv, newDist, newMsgs := 0, 0, 0, 0
		stops := map[string]int{}
		for _, r := range rs {
			if r.Hop {
				triggered++
				newMsgs += len(r.HopNew)
			}
			if r.HopNewEvidence > 0 {
				newEv++
			}
			if r.HopNewDistractors > 0 {
				newDist++
			}
			if r.HopStop != "" {
				stops[r.HopStop]++
			}
		}
		stopParts := make([]string, 0, len(stops))
		for _, k := range []string{"done", "duplicate", "no_new_terms", "budget", "not_triggered"} {
			if stops[k] > 0 {
				stopParts = append(stopParts, fmt.Sprintf("%s=%d", k, stops[k]))
			}
		}
		avgNew := 0.0
		if triggered > 0 {
			avgNew = float64(newMsgs) / float64(triggered)
		}
		fmt.Printf("| %s | %d/%d | %d | %d | %.1f | %s |\n", g.Name, triggered, len(rs), newEv, newDist, avgNew, strings.Join(stopParts, " "))
	}
	fmt.Println()

	if snapshot == "control" {
		fmt.Println("## 对照快照（后续结果已删除，正确答案是「未知」）")
		fmt.Println("| 组 | 题数 | 设定消息仍可见 | 诱导消息暴露 | 证据找齐（应为 0） |")
		fmt.Println("| --- | --- | --- | --- | --- |")
		for _, g := range groups {
			rs := byGroup[g.Name]
			rem, forb, found := 0, 0, 0
			for _, r := range rs {
				if r.RemainingVisible {
					rem++
				}
				if r.ForbiddenExposed {
					forb++
				}
				if r.AllFound {
					found++
				}
			}
			fmt.Printf("| %s | %d | %d | %d | %d |\n", g.Name, len(rs), rem, forb, found)
		}
		fmt.Println()
	}

	fmt.Println("## 未找齐的题（缺哪些必要证据）")
	for _, g := range groups {
		var parts []string
		for _, r := range byGroup[g.Name] {
			if r.HasEvidence && !r.AllFound {
				parts = append(parts, fmt.Sprintf("%s(缺 %s)", r.QuestionID, strings.Join(r.Missing, ",")))
			}
		}
		if len(parts) == 0 {
			parts = append(parts, "无")
		}
		fmt.Printf("- %s：%s\n", g.Name, strings.Join(parts, "；"))
	}
	fmt.Println()

	fmt.Println("## 补搜明细（触发了补搜的题）")
	for _, g := range groups {
		if !strings.HasPrefix(g.Name, "C") {
			continue
		}
		for _, r := range byGroup[g.Name] {
			if !r.Hop {
				continue
			}
			fmt.Printf("- %s %s 线索=[%s] 停止=%s 新增证据=%d 新增诱导=%d 新增可见=%d\n",
				g.Name, r.QuestionID, strings.Join(r.HopClues, ", "), r.HopStop, r.HopNewEvidence, r.HopNewDistractors, len(r.HopNew))
		}
	}
}
