package meme

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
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
	cfg.Meme.JargonThresholds = []int{3, 8, 20, 60}
	cfg.Meme.MinEvidenceActors = 2
	cfg.Meme.MinEvidenceSpanMinutes = 15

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

func TestJargonLearningSingleJudgeAndCacheRecall(t *testing.T) {
	prov := &scriptedMemeLLM{}
	prov.handler = func(req llm.ChatRequest) (*llm.ChatResult, error) {
		userText, _ := req.Messages[0].Content.(string)
		switch {
		case strings.Contains(req.SystemPrompt, "黑话与群梗提取器"):
			return &llm.ChatResult{Content: `[{"term":"大药","msg_id":1},{"term":"苹果","msg_id":2},{"term":"迷糊词","msg_id":7}]`}, nil
		case strings.Contains(req.SystemPrompt, "高标准群聊黑话语义审核裁判"):
			switch {
			case strings.Contains(userText, "「大药」"):
				return &llm.ChatResult{Content: `{"category":"inside_joke","confidence":5,"meaning":"指游戏或项目即将放出的重磅更新猛料","vibe":"等更新吃瓜起哄时常用","reason":"外人会误解为药品"}`}, nil
			case strings.Contains(userText, "「苹果」"):
				return &llm.ChatResult{Content: `{"category":"common_word","confidence":5,"meaning":"","vibe":"","reason":"常见水果"}`}, nil
			default:
				return &llm.ChatResult{Content: `{"category":"insufficient","confidence":2,"meaning":"","vibe":"","reason":"上下文不足"}`}, nil
			}
		default:
			return &llm.ChatResult{Content: `[]`}, nil
		}
	}

	eng, hist, _ := newTestMemeEnv(t, prov)
	base := time.Now().UTC().Add(-2 * time.Hour)
	msgs := []struct {
		actor   string
		content string
		offsetM int
	}{
		{"u0", "今晚发布会是不是有大药", 0},
		{"u1", "我先吃个苹果等直播", 3},
		{"u2", "听说这次大药直接端上新版本", 10},
		{"u3", "大药要来了大药要来了", 20},
		{"u4", "我也啃个苹果围观", 25},
		{"u5", "苹果真甜啊", 30},
		{"u6", "刚刚又刷到迷糊词", 32},
		{"u7", "迷糊词到底啥意思", 42},
		{"u8", "我也看到迷糊词了", 52},
	}
	for i, m := range msgs {
		_ = hist.AppendEvent(memory.HistoryEntry{
			ID:        fmt.Sprintf("m-%d", i),
			Source:    "qq",
			Channel:   "qq:group:100",
			Role:      "user",
			ActorID:   m.actor,
			ActorName: fmt.Sprintf("群友%d", i),
			Kind:      "message",
			Content:   m.content,
			Timestamp: base.Add(time.Duration(m.offsetM) * time.Minute),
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

	vague, err := eng.Store().GetJargonByNorm("迷糊词")
	if err != nil {
		t.Fatalf("GetJargonByNorm(迷糊词): %v", err)
	}
	if vague.Status != JargonCandidate || vague.LastInferredCount != 3 {
		t.Fatalf("expected insufficient term 迷糊词 to stay candidate with last_inferred_count=3, got %+v", vague)
	}

	// Single-call judge: 1 extraction + 3 judge calls = 4 (down from 1 + 9 = 10 in legacy 3-stage mode).
	prov.mu.Lock()
	nCalls := len(prov.calls)
	prov.mu.Unlock()
	if nCalls != 4 {
		t.Fatalf("expected exactly 4 LLM calls (1 extract + 3 single-call judges), got %d", nCalls)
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

func TestJargonHardFiltersAndWorkspaceAliases(t *testing.T) {
	eng, _, cfg := newTestMemeEnv(t, &scriptedMemeLLM{})
	ws, err := memory.NewWorkspace(cfg.DataDir, filepath.Join(cfg.DataDir, "home"))
	if err != nil {
		t.Fatalf("NewWorkspace: %v", err)
	}
	portraitsDir := filepath.Join(cfg.DataDir, "assets", "portraits")
	for _, fn := range []string{"yuki.png", "幽夜.png"} {
		if err := os.WriteFile(filepath.Join(portraitsDir, fn), []byte{0x89, 'P', 'N', 'G'}, 0o644); err != nil {
			t.Fatalf("write portrait %s: %v", fn, err)
		}
	}
	aliasPath := filepath.Join(portraitsDir, "aliases.yaml")
	if err := os.WriteFile(aliasPath, []byte("aliases:\n  yuki:\n    - 雪宝\n    - 雪雪\n  幽夜:\n    - 轩宝\n"), 0o644); err != nil {
		t.Fatalf("write aliases.yaml: %v", err)
	}
	eng.SetWorkspace(ws)

	entries := []memory.HistoryEntry{
		{ActorName: "BOT 柚子 (测试)"},
		{ActorName: "BUG 无妄生欢"},
		{ActorName: "前前前世"},
	}
	blocked := eng.buildBlockedNames(entries)

	mustReject := []string{
		"@3580583831", "/应令", "#napcat", "12345", "9999",
		"ai", "go", "low", "medium", "codex", "clash", "500", "push",
		"月白", "月宝", "白白", "幽夜", "幽夜夜夜夜", "夜夜", "轩宝",
		"yuki", "yukikikiki", "雪宝", "雪雪", "yuki的", "幽夜宝宝",
		"柚子", "小柚子", "柚子版", "柚子开发", "笨蛋幽夜", "无妄生欢", "前前",
	}
	for _, term := range mustReject {
		if isValidJargonCandidate(term, blocked) {
			t.Errorf("expected %q to be rejected by hard filter", term)
		}
	}

	mustAccept := []string{
		"大药", "（）", "277", "1017", "astra", "pro100",
		"五常", "柚子叶", "狐同款", "世界棋盘", "王娜娜",
	}
	for _, term := range mustAccept {
		if !isValidJargonCandidate(term, blocked) {
			t.Errorf("expected genuine group meme %q to pass hard filter", term)
		}
	}
}

func TestJargonCrossSpeakerAndTimeSpanGate(t *testing.T) {
	judgeCalls := 0
	prov := &scriptedMemeLLM{}
	prov.handler = func(req llm.ChatRequest) (*llm.ChatResult, error) {
		switch {
		case strings.Contains(req.SystemPrompt, "黑话与群梗提取器"):
			return &llm.ChatResult{Content: `[{"term":"大药","msg_id":1}]`}, nil
		case strings.Contains(req.SystemPrompt, "高标准群聊黑话语义审核裁判"):
			judgeCalls++
			return &llm.ChatResult{Content: `{"category":"inside_joke","confidence":5,"meaning":"重磅更新猛料","vibe":"吃瓜起哄","reason":"群内黑话"}`}, nil
		default:
			return &llm.ChatResult{Content: `[]`}, nil
		}
	}

	eng, hist, _ := newTestMemeEnv(t, prov)
	base := time.Now().UTC().Add(-2 * time.Hour)

	// Case 1: Multiple actors, but all within 2 minutes (< 15m MinEvidenceSpanMinutes) -> must NOT judge yet.
	for i := 0; i < 3; i++ {
		_ = hist.AppendEvent(memory.HistoryEntry{
			ID: fmt.Sprintf("burst-%d", i), Source: "qq", Channel: "qq:group:400",
			Role: "user", ActorID: fmt.Sprintf("u%d", i), ActorName: fmt.Sprintf("群友%d", i),
			Kind: "message", Content: "今晚有大药", Timestamp: base.Add(time.Duration(i*30) * time.Second),
		})
	}
	eng.RunChannelBatchNow(context.Background(), "qq:group:400")
	if judgeCalls != 0 {
		t.Fatalf("expected 0 judge calls for 1-minute burst, got %d", judgeCalls)
	}
	j, _ := eng.Store().GetJargonByNorm("大药")
	if j.Status != JargonCandidate {
		t.Fatalf("expected 大药 to remain candidate after short burst, got %+v", j)
	}

	// Case 2: Another batch 25 minutes later -> span >= 15m and actors >= 2 -> judge fires and activates!
	for i := 0; i < 3; i++ {
		_ = hist.AppendEvent(memory.HistoryEntry{
			ID: fmt.Sprintf("later-%d", i), Source: "qq", Channel: "qq:group:400",
			Role: "user", ActorID: fmt.Sprintf("u%d", i+5), ActorName: fmt.Sprintf("群友%d", i+5),
			Kind: "message", Content: "还在等大药呢", Timestamp: base.Add(time.Duration(25+i) * time.Minute),
		})
	}
	eng.RunChannelBatchNow(context.Background(), "qq:group:400")
	if judgeCalls != 1 {
		t.Fatalf("expected 1 judge call once cross-time & cross-speaker gate met, got %d", judgeCalls)
	}
	j2, _ := eng.Store().GetJargonByNorm("大药")
	if j2.Status != JargonActive {
		t.Fatalf("expected 大药 to become active, got %+v", j2)
	}
}

func TestJargonDormancyCutoffAndStalePrune(t *testing.T) {
	eng, _, _ := newTestMemeEnv(t, &scriptedMemeLLM{})
	now := time.Now().UTC()

	// Dormant active jargon (50 days old) must stop injecting; dormant pinned (60 days old) must still inject.
	dormant, err := eng.Store().RecordJargonSighting("老梗", 1, now.AddDate(0, 0, -50))
	if err != nil {
		t.Fatalf("RecordJargonSighting(老梗): %v", err)
	}
	if err := eng.Store().UpdateJargonInference(dormant.ID, JargonActive, "五十天前的旧梗", "老梗", 4, now.AddDate(0, 0, -50)); err != nil {
		t.Fatalf("UpdateJargonInference(老梗): %v", err)
	}
	if _, err := eng.Store().PinJargon("常驻梗", "永不过期的核心梗", "核心", MatchAuto, now.AddDate(0, 0, -60)); err != nil {
		t.Fatalf("PinJargon(常驻梗): %v", err)
	}

	matches := eng.MatchJargons([]string{"今天聊聊老梗和常驻梗"}, nil, 4, 360)
	if len(matches) != 1 || matches[0].Jargon.Term != "常驻梗" {
		t.Fatalf("expected only pinned 常驻梗 to match and dormant 老梗 to be skipped, got %+v", matches)
	}

	// Stale candidate pruning: removes candidate with seen <= 2 and last_seen < now-14d only.
	_, _ = eng.Store().RecordJargonSighting("僵尸词", 10, now.AddDate(0, 0, -20))
	_, _ = eng.Store().RecordJargonSighting("新词", 11, now.AddDate(0, 0, -2))
	for i := 0; i < 3; i++ {
		_, _ = eng.Store().RecordJargonSighting("高频旧词", int64(20+i), now.AddDate(0, 0, -20))
	}

	removed, err := eng.Store().PruneStaleCandidates(now.AddDate(0, 0, -14), 2)
	if err != nil || removed != 1 {
		t.Fatalf("PruneStaleCandidates: removed=%d err=%v (want 1)", removed, err)
	}
	if _, err := eng.Store().GetJargonByNorm("僵尸词"); err == nil {
		t.Fatalf("expected 僵尸词 to be pruned")
	}
	if _, err := eng.Store().GetJargonByNorm("新词"); err != nil {
		t.Fatalf("expected recent 新词 to survive pruning, err=%v", err)
	}
	if _, err := eng.Store().GetJargonByNorm("高频旧词"); err != nil {
		t.Fatalf("expected seen=3 高频旧词 to survive pruning, err=%v", err)
	}
}

func TestQuotaHoldPausesLearningWithoutFallback(t *testing.T) {
	prov := &scriptedMemeLLM{}
	prov.handler = func(req llm.ChatRequest) (*llm.ChatResult, error) {
		return nil, &llm.Error{
			Code:       "RATE_LIMITED",
			StatusCode: 429,
			Message:    `{"error":{"message":"model_limit_hold: quota exhausted"}}`,
			Retryable:  false,
		}
	}
	eng, _, _ := newTestMemeEnv(t, prov)

	if _, err := eng.chatWithMemeTask(context.Background(), "sys", "first"); err == nil {
		t.Fatalf("expected quota hold error")
	}
	// Must NOT fall back to glance_task or chat_task (exactly 1 LLM call).
	prov.mu.Lock()
	afterFirst := len(prov.calls)
	prov.mu.Unlock()
	if afterFirst != 1 {
		t.Fatalf("expected 1 call without fallback on model_limit_hold, got %d", afterFirst)
	}

	// Second call during 10m cooldown must short-circuit locally without hitting provider.
	if _, err := eng.chatWithMemeTask(context.Background(), "sys", "second"); err == nil {
		t.Fatalf("expected cooldown error")
	}
	prov.mu.Lock()
	afterSecond := len(prov.calls)
	prov.mu.Unlock()
	if afterSecond != 1 {
		t.Fatalf("expected cooldown short-circuit with still 1 call, got %d", afterSecond)
	}
}
