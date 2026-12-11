package core

import (
	"context"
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

type cacheCaptureProvider struct {
	mu   sync.Mutex
	reqs []llm.ChatRequest
}

func (p *cacheCaptureProvider) Chat(_ context.Context, req llm.ChatRequest) (*llm.ChatResult, error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	copied := req
	copied.Messages = append([]llm.Message(nil), req.Messages...)
	p.reqs = append(p.reqs, copied)
	return &llm.ChatResult{Content: "ok"}, nil
}

func (p *cacheCaptureProvider) GenerateImage(_ context.Context, _ llm.ImageRequest) (*llm.ImageResult, error) {
	return nil, nil
}

func TestAnchoredEpochHistoryAndStaticSystemPrompt(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	cfg.Loop.HistoryMessages = 4
	cfg.NapCat.MasterID = "10001"
	ws, err := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	if err != nil {
		t.Fatal(err)
	}
	store, err := memory.OpenStore(cfg.DataDir)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()

	ch := "qq:private:10001"
	base := time.Now().UTC().Add(-2 * time.Minute)
	// Seed 4 historical events including one with a sticker attachment.
	for i := 1; i <= 4; i++ {
		media := "[]"
		if i == 2 {
			media = `[{"kind":"sticker","path":"/tmp/st1.png","caption":"旧描述"}]`
		}
		if err := store.AppendEvent(memory.HistoryEntry{
			ID:        fmt.Sprintf("seed-%d", i),
			Source:    "qq",
			Channel:   ch,
			Role:      "user",
			ActorID:   "10001",
			ActorName: "临雀",
			Kind:      "message",
			Content:   fmt.Sprintf("历史消息 %d", i),
			MediaJSON: media,
			Timestamp: base.Add(time.Duration(i) * time.Second),
		}); err != nil {
			t.Fatal(err)
		}
	}

	prov := &cacheCaptureProvider{}
	being := NewBeing(cfg, prov, ws, store, nil)

	// Turn 1
	being.ProcessBatch(context.Background(), []Event{{
		ID:              "turn-1",
		Source:          "qq",
		Channel:         ch,
		Actor:           Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind:            "message",
		Content:         "第一句新消息",
		AddressedToSelf: true,
		Timestamp:       time.Now().UTC(),
	}})

	// Simulate volatile changes between Turn 1 and Turn 2:
	// 1) Async sticker caption backfill in SQLite for seed-2 (inside frozen anchor)
	_ = store.UpdateEventStickerCaption("seed-2", "/tmp/st1.png", "新回写描述")
	// 2) Add a new portrait file
	pDir := filepath.Join(dir, "assets", "portraits", "测试角色")
	_ = os.MkdirAll(pDir, 0o755)
	_ = os.WriteFile(filepath.Join(pDir, "ref.png"), []byte{0x89, 'P', 'N', 'G'}, 0o644)
	// 3) Schedule a pending wake
	_ = store.ScheduleWake(memory.Wake{
		ID:      "wake-test-1",
		Channel: ch,
		DueAt:   time.Now().UTC().Add(time.Hour),
		Note:    "一小时后测试唤醒",
		Status:  "pending",
	})

	// Turn 2 (within epoch TTL)
	being.ProcessBatch(context.Background(), []Event{{
		ID:              "turn-2",
		Source:          "qq",
		Channel:         ch,
		Actor:           Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind:            "message",
		Content:         "第二句新消息",
		AddressedToSelf: true,
		Timestamp:       time.Now().UTC(),
	}})

	// Turn 3 (job_done on the SAME channel — previously flipped includeWorkContext in systemPrompt!)
	being.ProcessBatch(context.Background(), []Event{{
		ID:        "turn-3-job",
		Source:    "job",
		Channel:   ch,
		Actor:     Actor{ID: "system", Name: "spawn_task"},
		Kind:      "job_done",
		Content:   "后台任务完成了",
		Timestamp: time.Now().UTC(),
	}})

	prov.mu.Lock()
	defer prov.mu.Unlock()
	if len(prov.reqs) != 3 {
		t.Fatalf("expected 3 LLM calls, got %d", len(prov.reqs))
	}
	r1, r2, r3 := prov.reqs[0], prov.reqs[1], prov.reqs[2]

	// 1. SystemPrompt MUST be 100% byte-for-byte identical across all 3 turns despite portrait, wake, and job_done!
	if r1.SystemPrompt != r2.SystemPrompt || r1.SystemPrompt != r3.SystemPrompt {
		t.Fatalf("expected 100%% static systemPrompt across turns:\nr1=%q\nr2=%q\nr3=%q", r1.SystemPrompt, r2.SystemPrompt, r3.SystemPrompt)
	}
	// Volatile portrait & wake should appear in Turn 2's triggering user message, NOT systemPrompt.
	if strings.Contains(r2.SystemPrompt, "测试角色") || strings.Contains(r2.SystemPrompt, "wake-test-1") {
		t.Fatalf("volatile portrait/wake leaked into systemPrompt: %q", r2.SystemPrompt)
	}
	lastMsg2, _ := r2.Messages[len(r2.Messages)-1].Content.(string)
	if !strings.Contains(lastMsg2, "测试角色") || !strings.Contains(lastMsg2, "wake-test-1") {
		t.Fatalf("expected portrait and wake in triggering user message tail, got %q", lastMsg2)
	}

	// 2. PromptCacheKey MUST stay identical within the epoch.
	if r1.PromptCacheKey == "" || r1.PromptCacheKey != r2.PromptCacheKey || r1.PromptCacheKey != r3.PromptCacheKey {
		t.Fatalf("expected stable PromptCacheKey within epoch, got %q / %q / %q", r1.PromptCacheKey, r2.PromptCacheKey, r3.PromptCacheKey)
	}

	// 3. Alternating user(anchor) -> assistant(bridge) -> user(delta+trigger) structure:
	// ZERO consecutive user messages, and messages[0..1] stay 100% byte-identical across turns!
	for idx, r := range []llm.ChatRequest{r1, r2, r3} {
		if len(r.Messages) != 3 {
			t.Fatalf("turn %d: expected exactly 3 messages [user, assistant, user], got %d", idx+1, len(r.Messages))
		}
		if r.Messages[0].Role != "user" || r.Messages[1].Role != "assistant" || r.Messages[2].Role != "user" {
			t.Fatalf("turn %d: expected alternating user/assistant/user roles, got %s/%s/%s",
				idx+1, r.Messages[0].Role, r.Messages[1].Role, r.Messages[2].Role)
		}
	}
	a1, _ := r1.Messages[0].Content.(string)
	a2, _ := r2.Messages[0].Content.(string)
	a3, _ := r3.Messages[0].Content.(string)
	if a1 == "" || a1 != a2 || a1 != a3 {
		t.Fatalf("expected frozen messages[0] anchor to stay byte-identical:\na1=%q\na2=%q\na3=%q", a1, a2, a3)
	}
	if r1.Messages[1].Content != r2.Messages[1].Content || r1.Messages[1].Content != r3.Messages[1].Content {
		t.Fatalf("expected assistant bridge messages[1] to stay byte-identical")
	}

	// 4. Delta prefix inside messages[2] grows strictly append-only from Turn 2 -> Turn 3.
	u2, _ := r2.Messages[2].Content.(string)
	u3, _ := r3.Messages[2].Content.(string)
	if !strings.Contains(u2, "[该通道后续记录") || !strings.Contains(u2, "第一句新消息") {
		t.Fatalf("expected turn 2 user message to include delta with turn 1 message, got %q", u2)
	}
	d2Prefix := strings.Split(u2, "\n\n[")[0]
	if !strings.HasPrefix(u3, d2Prefix) || !strings.Contains(u3, "第二句新消息") {
		t.Fatalf("expected turn 3 delta prefix to extend turn 2 delta append-only:\nd2Prefix=%q\nu3=%q", d2Prefix, u3)
	}
}

func TestAnchoredEpochRollsOnIdleTTL(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	ws, _ := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	store, _ := memory.OpenStore(cfg.DataDir)
	defer store.Close()

	ch := "qq:private:10001"
	_ = store.AppendEvent(memory.HistoryEntry{
		ID: "s1", Source: "qq", Channel: ch, Role: "user", ActorID: "10001", ActorName: "临雀", Kind: "message", Content: "hi", Timestamp: time.Now().UTC().Add(-time.Minute),
	})
	being := NewBeing(cfg, &cacheCaptureProvider{}, ws, store, nil)
	being.epochIdleTTL = 10 * time.Second

	t0 := time.Now()
	_, _, _, key1 := being.buildAnchoredChannelHistory(ch, map[string]bool{}, t0)
	_, _, _, key2 := being.buildAnchoredChannelHistory(ch, map[string]bool{}, t0.Add(5*time.Second))
	_, _, _, key3 := being.buildAnchoredChannelHistory(ch, map[string]bool{}, t0.Add(20*time.Second))

	if key1 == "" || key1 != key2 {
		t.Fatalf("expected same epoch within idle TTL: %q vs %q", key1, key2)
	}
	if key3 == key1 {
		t.Fatalf("expected epoch to roll after exceeding idle TTL: %q vs %q", key1, key3)
	}
}
