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

	// Verify matching across another channel (unified global pool).
	hint := eng.BuildTurnHint(TurnInput{
		Channel:      "qq:private:200",
		CurrentTexts: []string{"听说今晚有大药，顺便吃苹果"},
	})
	if !strings.Contains(hint, "大药") || strings.Contains(hint, "苹果") {
		t.Fatalf("expected hint to contain 大药 and exclude rejected 苹果, got:\n%s", hint)
	}
}

func TestJargonPinDisableAndGlobalPool(t *testing.T) {
	eng, _, _ := newTestMemeEnv(t, &scriptedMemeLLM{})
	now := time.Now().UTC()

	// Pin a single-char jargon with auto exact_punct detection.
	pinned, err := eng.Store().PinJargon("典", "指经典复刻/又来了", "起哄调侃常用", "", now)
	if err != nil {
		t.Fatalf("PinJargon: %v", err)
	}
	if pinned.MatchMode != MatchExactPunct || pinned.Status != JargonPinned {
		t.Fatalf("expected single-CJK pinned jargon with exact_punct, got %+v", pinned)
	}

	// Unrelated substring "字典" must not match, while "典！" in another channel must match.
	noHit := eng.BuildTurnHint(TurnInput{
		Channel:      "qq:group:999",
		CurrentTexts: []string{"查一下新华字典"},
	})
	if noHit != "" {
		t.Fatalf("expected no match for 字典, got: %s", noHit)
	}
	hit := eng.BuildTurnHint(TurnInput{
		Channel:      "qq:private:12345",
		CurrentTexts: []string{"典！太典了"},
	})
	if !strings.Contains(hit, "典") || !strings.Contains(hit, "经典复刻") {
		t.Fatalf("expected unified global pool match in private channel, got: %s", hit)
	}

	// Disable and ensure sighting never reactivates it.
	n, err := eng.Store().DisableByQuery("典")
	if err != nil || n != 1 {
		t.Fatalf("expected 1 disabled jargon, got n=%d err=%v", n, err)
	}
	afterSight, err := eng.Store().RecordJargonSighting("典", 42, now.Add(time.Minute))
	if err != nil || afterSight.Status != JargonDisabled {
		t.Fatalf("expected disabled jargon to stay disabled on sighting, got %+v err=%v", afterSight, err)
	}
	afterDisable := eng.BuildTurnHint(TurnInput{
		Channel:      "qq:group:999",
		CurrentTexts: []string{"典！"},
	})
	if afterDisable != "" {
		t.Fatalf("expected disabled jargon not to inject, got: %s", afterDisable)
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
	if nCalls < 1 {
		t.Fatalf("expected jargon learner to run asynchronously, got %d LLM calls", nCalls)
	}
}
