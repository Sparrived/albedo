package meme

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

type scriptedMemeLLM struct {
	mu      sync.Mutex
	handler func(req llm.ChatRequest) (*llm.ChatResult, error)
	calls   []llm.ChatRequest
}

func (p *scriptedMemeLLM) Chat(_ context.Context, req llm.ChatRequest) (*llm.ChatResult, error) {
	p.mu.Lock()
	p.calls = append(p.calls, req)
	h := p.handler
	p.mu.Unlock()
	if h != nil {
		return h(req)
	}
	return &llm.ChatResult{Content: "[]"}, nil
}

func (p *scriptedMemeLLM) GenerateImage(_ context.Context, _ llm.ImageRequest) (*llm.ImageResult, error) {
	return nil, fmt.Errorf("not implemented")
}

func newTestMemeEnv(t *testing.T, prov llm.Provider) (*Engine, *memory.Store, *config.Config) {
	t.Helper()
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.Name = "月白"
	cfg.Aliases = []string{"月宝"}
	cfg.NapCat.SelfID = "99999"
	cfg.NapCat.KnownBotIDs = []string{"88888"}
	cfg.Meme.MinMessagesPerBatch = 4
	cfg.Meme.LearnCooldownSeconds = 1

	hist, err := memory.OpenStore(dir)
	if err != nil {
		t.Fatalf("OpenStore: %v", err)
	}
	t.Cleanup(func() { _ = hist.Close() })

	eng, err := NewEngine(cfg, prov, hist, nil)
	if err != nil {
		t.Fatalf("NewEngine: %v", err)
	}
	return eng, hist, cfg
}

func TestBoundarySafeTermMatching(t *testing.T) {
	cases := []struct {
		text string
		term string
		mode string
		want bool
	}{
		{"这把 gg 了", "gg", MatchAuto, true},
		{"GG! 开下一把", "gg", MatchAuto, true},
		{"it is bigger than before", "gg", MatchAuto, false},
		{"eggplant", "gg", MatchAuto, false},
		{"大佬真 6 啊", "6", MatchAuto, true},
		{"2026年了", "6", MatchAuto, false},
		{"今晚有大药吗", "大药", MatchAuto, true},
		{"典！", "典", MatchAuto, true},
		{"典", "典", MatchAuto, true},
		{"去查一下字典吧", "典", MatchAuto, false},
		{"经典操作", "典", MatchExactPunct, false},
		{"经典", "典", MatchExactPunct, false},
		{"这个词叫go语言", "go", MatchAuto, true},
		{"going home", "go", MatchAuto, false},
	}
	for _, tc := range cases {
		if got := MatchesTerm(tc.text, tc.term, tc.mode); got != tc.want {
			t.Errorf("MatchesTerm(%q, %q, %q) = %v, want %v", tc.text, tc.term, tc.mode, got, tc.want)
		}
	}
}

func TestJargonLearningThreeStageSelfConsistencyAndCacheRecall(t *testing.T) {
	prov := &scriptedMemeLLM{}
	prov.handler = func(req llm.ChatRequest) (*llm.ChatResult, error) {
		userText, _ := req.Messages[0].Content.(string)
		switch {
		case strings.Contains(req.SystemPrompt, "黑话与群梗提取器"):
			return &llm.ChatResult{Content: `[{"term":"大药","msg_id":1},{"term":"苹果","msg_id":2}]`}, nil
		case strings.Contains(req.SystemPrompt, "群聊黑话语义分析师"):
			if strings.Contains(userText, "「大药」") {
				return &llm.ChatResult{Content: `{"meaning":"指游戏或项目即将放出的重磅更新猛料","vibe":"等更新吃瓜起哄时常用","no_info":false}`}, nil
			}
			return &llm.ChatResult{Content: `{"meaning":"一种常见的红色水果","vibe":"日常闲聊","no_info":false}`}, nil
		case strings.Contains(req.SystemPrompt, "中文词义分析师"):
			if strings.Contains(userText, "「大药」") {
				return &llm.ChatResult{Content: `{"meaning":"字面意思是药效很强的中药或西药"}`}, nil
			}
			return &llm.ChatResult{Content: `{"meaning":"常见的水果"}`}, nil
		case strings.Contains(req.SystemPrompt, "语义对比裁判"):
			if strings.Contains(userText, "词条：大药") {
				return &llm.ChatResult{Content: `{"is_similar":false,"reason":"群内指重磅更新而非药品"}`}, nil
			}
			return &llm.ChatResult{Content: `{"is_similar":true,"reason":"都是指水果"}`}, nil
		default:
			return &llm.ChatResult{Content: `[]`}, nil
		}
	}

	eng, hist, _ := newTestMemeEnv(t, prov)
	base := time.Now().UTC().Add(-10 * time.Minute)
	msgs := []string{
		"今晚发布会是不是有大药",
		"我先吃个苹果等直播",
		"听说这次大药直接端上新版本",
		"大药要来了大药要来了",
		"我也啃个苹果围观",
		"苹果真甜啊",
	}
	for i, content := range msgs {
		_ = hist.AppendEvent(memory.HistoryEntry{
			ID:        fmt.Sprintf("m-%d", i),
			Source:    "qq",
			Channel:   "qq:group:100",
			Role:      "user",
			ActorID:   fmt.Sprintf("u%d", i),
			ActorName: fmt.Sprintf("群友%d", i),
			Kind:      "message",
			Content:   content,
			Timestamp: base.Add(time.Duration(i) * time.Second),
		})
	}

	// Run jargon learner directly via RunChannelBatchNow.
	eng.RunChannelBatchNow(context.Background(), "qq:group:100")

	dayao, err := eng.Store().GetJargonByNorm("大药")
	if err != nil {
		t.Fatalf("GetJargonByNorm(大药): %v", err)
	}
	if dayao.Status != JargonActive || !strings.Contains(dayao.Meaning, "重磅更新") || !strings.Contains(dayao.Vibe, "起哄") {
		t.Fatalf("expected 大药 to be active with meaning+vibe, got %+v", dayao)
	}
	if dayao.SeenCount != 3 {
		t.Fatalf("expected 大药 seen_count=3 (mechanical recall counted all 3 occurrences), got %d", dayao.SeenCount)
	}

	logs, err := eng.Store().GetInferenceLogs(dayao.ID, 5)
	if err != nil || len(logs) != 1 || logs[0].ResultStatus != JargonActive {
		t.Fatalf("expected 1 inference log for 大药, got %+v err=%v", logs, err)
	}

	apple, err := eng.Store().GetJargonByNorm("苹果")
	if err != nil {
		t.Fatalf("GetJargonByNorm(苹果): %v", err)
	}
	if apple.Status != JargonRejected {
		t.Fatalf("expected ordinary word 苹果 to be rejected, got %+v", apple)
	}

	// Verify budget & matching across another channel (unified global pool).
	hint := eng.BuildTurnHint(TurnInput{
		Channel:      "qq:private:200",
		CurrentTexts: []string{"听说今晚有大药，顺便吃苹果"},
	})
	if !strings.Contains(hint, "大药") || strings.Contains(hint, "苹果") {
		t.Fatalf("expected hint to contain 大药 and exclude rejected 苹果, got:\n%s", hint)
	}
}

func TestExpressionSelfReflectDedupAndAntiCringeGates(t *testing.T) {
	failReview := false
	prov := &scriptedMemeLLM{}
	prov.handler = func(req llm.ChatRequest) (*llm.ChatResult, error) {
		if strings.Contains(req.SystemPrompt, "接梗与表达习惯提炼器") {
			return &llm.ChatResult{Content: `[
				{"kind":"riff","situation":"群友立下必翻车flag","triggers":["flag","稳了","绝对不会"],"style":"先截个图留证","msg_id":1},
				{"kind":"phrasing","situation":"吐槽不合适的话","triggers":["哈哈"],"style":"这是能说的吗脏话版","msg_id":2}
			]`}, nil
		}
		if strings.Contains(req.SystemPrompt, "表达风格审核员") {
			if failReview {
				return &llm.ChatResult{Content: "not-valid-json"}, nil
			}
			return &llm.ChatResult{Content: `{"results":[{"idx":0,"suitable":true,"reason":"自然幽默"},{"idx":1,"suitable":false,"reason":"包含脏话不合适"}]}`}, nil
		}
		return &llm.ChatResult{Content: `[]`}, nil
	}

	eng, hist, _ := newTestMemeEnv(t, prov)
	base := time.Now().UTC().Add(-5 * time.Minute)
	// Seed private chat messages (verifying private chat learns too!).
	privMsgs := []string{
		"这把稳了绝对不会翻车",
		"哈哈哈太离谱了",
		"立这么大flag不怕打脸吗",
		"赶紧截图留念",
	}
	for i, txt := range privMsgs {
		_ = hist.AppendEvent(memory.HistoryEntry{
			ID:        fmt.Sprintf("p-%d", i),
			Source:    "qq",
			Channel:   "qq:private:10001",
			Role:      "user",
			ActorID:   "10001",
			ActorName: "临雀",
			Kind:      "message",
			Content:   txt,
			Timestamp: base.Add(time.Duration(i) * time.Second),
		})
	}

	// First test Fail-Closed when AI review output is malformed.
	failReview = true
	eng.RunChannelBatchNow(context.Background(), "qq:private:10001")
	list0, _ := eng.Store().ListExpressions("", "", 10)
	if len(list0) != 0 {
		t.Fatalf("expected 0 expressions when AI review fails (fail-closed), got %+v", list0)
	}

	// Reset cursor by testing on a fresh channel or advancing new messages with valid review.
	failReview = false
	for i, txt := range privMsgs {
		_ = hist.AppendEvent(memory.HistoryEntry{
			ID:        fmt.Sprintf("p2-%d", i),
			Source:    "qq",
			Channel:   "qq:private:10001",
			Role:      "user",
			ActorID:   "10001",
			ActorName: "临雀",
			Kind:      "message",
			Content:   txt,
			Timestamp: base.Add(time.Duration(10+i) * time.Second),
		})
	}
	eng.RunChannelBatchNow(context.Background(), "qq:private:10001")

	exprs, err := eng.Store().ListExpressions("", "", 10)
	if err != nil || len(exprs) != 1 {
		t.Fatalf("expected 1 approved active expression from private chat, got %+v err=%v", exprs, err)
	}
	if exprs[0].Status != ExprActive || exprs[0].Style != "先截个图留证" {
		t.Fatalf("unexpected expression stored: %+v", exprs[0])
	}

	// Gate 1: Zero relevance -> MUST return empty (no top-count fallback!).
	none := eng.SelectExpressions([]string{"今天晚上吃什么晚饭好呢"}, nil, nil, 2, 15*time.Minute, 260)
	if len(none) != 0 {
		t.Fatalf("expected 0 expressions on unrelated topic, got %+v", none)
	}

	// Gate 2: Self-echo suppression -> skipped if assistant already said it recently.
	echoed := eng.SelectExpressions([]string{"这把稳了"}, nil, []string{"哈哈那我先截个图留证哦"}, 2, 15*time.Minute, 260)
	if len(echoed) != 0 {
		t.Fatalf("expected self-echo suppression to skip recently used style, got %+v", echoed)
	}

	// Valid relevant hit in a group chat (unified global pool across private->group).
	hit := eng.SelectExpressions([]string{"这次绝对不会翻车，稳了！"}, nil, nil, 2, 15*time.Minute, 260)
	if len(hit) != 1 || hit[0].Expression.ID != exprs[0].ID {
		t.Fatalf("expected relevant hit across unified global pool, got %+v", hit)
	}

	// Gate 3: Cooldown -> immediate repeat call must be suppressed.
	again := eng.SelectExpressions([]string{"这把也稳了！"}, nil, nil, 2, 15*time.Minute, 260)
	if len(again) != 0 {
		t.Fatalf("expected cooldown to suppress immediate reuse, got %+v", again)
	}

	// Dedup check: upserting near-duplicate style increments seen_count instead of inserting new row.
	merged, created, err := eng.Store().UpsertExpression(ExprKindRiff, "有人立flag", []string{"立flag"}, "先截个图留证！", ExprActive, "ai", 0, time.Now().UTC())
	if err != nil || created || merged.SeenCount != 2 {
		t.Fatalf("expected near-duplicate style to merge (created=%v seen=%d err=%v)", created, merged.SeenCount, err)
	}

	// Disabled items must stay disabled and never be resurrected.
	n1, n2, err := eng.Store().DisableByQuery("截个图")
	if err != nil || n1 != 0 || n2 != 1 {
		t.Fatalf("expected DisableByQuery to disable 1 expression, got n1=%d n2=%d err=%v", n1, n2, err)
	}
	resurrected, _, err := eng.Store().UpsertExpression(ExprKindRiff, "群友立下必翻车flag", []string{"稳了"}, "先截个图留证", ExprActive, "ai", 0, time.Now().UTC())
	if err != nil || resurrected.Status != ExprDisabled {
		t.Fatalf("expected disabled expression never to resurrect, got %+v err=%v", resurrected, err)
	}
}

func TestObserveChannelAsyncRespectsBotsAndTriggersInBackground(t *testing.T) {
	prov := &scriptedMemeLLM{}
	prov.handler = func(req llm.ChatRequest) (*llm.ChatResult, error) {
		b, _ := json.Marshal([]map[string]any{})
		return &llm.ChatResult{Content: string(b)}, nil
	}
	eng, hist, _ := newTestMemeEnv(t, prov)
	base := time.Now().UTC()

	// Insert 3 bot messages (ignored) and 4 real human messages (reaches MinMessagesPerBatch=4).
	for i := 0; i < 3; i++ {
		_ = hist.AppendEvent(memory.HistoryEntry{
			ID: fmt.Sprintf("bot-%d", i), Source: "qq", Channel: "qq:group:300",
			Role: "user", ActorID: "88888", ActorName: "OtherBot", Kind: "message",
			Content: "bot chatter", Timestamp: base.Add(time.Duration(i) * time.Second),
		})
	}
	for i := 0; i < 4; i++ {
		_ = hist.AppendEvent(memory.HistoryEntry{
			ID: fmt.Sprintf("hum-%d", i), Source: "qq", Channel: "qq:group:300",
			Role: "user", ActorID: "20001", ActorName: "群友甲", Kind: "message",
			Content: fmt.Sprintf("今天群里好热闹呀 第%d句", i), Timestamp: base.Add(time.Duration(10+i) * time.Second),
		})
	}

	eng.ObserveChannel(context.Background(), "qq:group:300")
	eng.Wait()

	prov.mu.Lock()
	nCalls := len(prov.calls)
	prov.mu.Unlock()
	if nCalls < 2 {
		t.Fatalf("expected both jargon and expression learners to run asynchronously, got %d LLM calls", nCalls)
	}
}
