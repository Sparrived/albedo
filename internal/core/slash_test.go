package core

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"sync"
	"testing"
	"time"

	"github.com/Sparrived/albedo/internal/channel"
	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

type slashFakeChannel struct {
	mu   sync.Mutex
	sent []channel.OutgoingMessage
}

func (f *slashFakeChannel) Name() string { return "qq" }
func (f *slashFakeChannel) Send(_ context.Context, msg channel.OutgoingMessage) (string, error) {
	f.mu.Lock()
	f.sent = append(f.sent, msg)
	f.mu.Unlock()
	return "m-slash-1", nil
}
func (f *slashFakeChannel) count() int {
	f.mu.Lock()
	defer f.mu.Unlock()
	return len(f.sent)
}

func TestSlashFastPathBypassesLLMAndSendsImage(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	ws, err := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	if err != nil {
		t.Fatal(err)
	}
	store, err := memory.OpenStore(cfg.DataDir)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()

	// Create a fake rendered PNG under ~/gacha_renders/
	renderDir := filepath.Join(cfg.HomeDir, "gacha_renders")
	_ = os.MkdirAll(renderDir, 0o755)
	pngPath := filepath.Join(renderDir, "draw_test.png")
	_ = os.WriteFile(pngPath, []byte("\x89PNG\r\n\x1a\nfake"), 0o644)

	var gotActorID, gotChannel, gotText string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotActorID = r.Header.Get("X-Albedo-Actor-Id")
		gotChannel = r.Header.Get("X-Albedo-Channel")
		var req struct {
			Text string `json:"text"`
		}
		_ = json.NewDecoder(r.Body).Decode(&req)
		gotText = req.Text
		_ = json.NewEncoder(w).Encode(map[string]any{
			"handled":         true,
			"text":            "",
			"images":          []string{"~/gacha_renders/draw_test.png"},
			"history_summary": "抽卡结果：No.001 临雀",
		})
	}))
	defer srv.Close()

	// Pass nil LLM provider — if ProcessBatch tried calling LLM, it would panic!
	being := NewBeing(cfg, nil, ws, store, nil)
	ch := &slashFakeChannel{}
	being.RegisterChannel(ch)
	being.RegisterSlashRoute([]string{"/抽卡", "/图鉴"}, srv.URL, map[string]string{"Authorization": "Bearer secret"})

	being.ProcessBatch(context.Background(), []Event{{
		ID:              "ev-1",
		Source:          "qq",
		Channel:         "qq:group:1057020972",
		Actor:           Actor{ID: "2388389247", Name: "临雀", IsMaster: true},
		Kind:            "message",
		Content:         "/抽卡",
		PlatformMsgID:   "msg-99",
		AddressedToSelf: true,
	}})

	if gotActorID != "2388389247" || gotChannel != "qq:group:1057020972" || gotText != "/抽卡" {
		t.Fatalf("unexpected slash request: actor=%q ch=%q text=%q", gotActorID, gotChannel, gotText)
	}
	if len(ch.sent) != 1 || ch.sent[0].Text != "" || len(ch.sent[0].ImagePaths) != 1 || ch.sent[0].ImagePaths[0] != pngPath {
		t.Fatalf("expected direct image-only reply, got %+v", ch.sent)
	}
	if ch.sent[0].ReplyToID != "msg-99" {
		t.Fatalf("expected reply to triggering msg_id, got %q", ch.sent[0].ReplyToID)
	}
}

type blockingLLMProvider struct {
	started chan struct{}
	release chan struct{}
}

func (p *blockingLLMProvider) Chat(ctx context.Context, _ llm.ChatRequest) (*llm.ChatResult, error) {
	select {
	case p.started <- struct{}{}:
	default:
	}
	select {
	case <-p.release:
		return &llm.ChatResult{Content: "done"}, nil
	case <-ctx.Done():
		return nil, ctx.Err()
	}
}

func (p *blockingLLMProvider) GenerateImage(_ context.Context, _ llm.ImageRequest) (*llm.ImageResult, error) {
	return nil, nil
}

func TestSlashFastPathDoesNotBlockBehindLongTurn(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	cfg.Loop.GroupDebounceMs = 0
	cfg.Loop.PrivateDebounceMs = 0
	ws, err := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	if err != nil {
		t.Fatal(err)
	}
	store, err := memory.OpenStore(cfg.DataDir)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{
			"handled": true,
			"text":    "抽卡成功！",
		})
	}))
	defer srv.Close()

	prov := &blockingLLMProvider{
		started: make(chan struct{}, 1),
		release: make(chan struct{}),
	}
	being := NewBeing(cfg, prov, ws, store, nil)
	ch := &slashFakeChannel{}
	being.RegisterChannel(ch)
	being.RegisterSlashRoute([]string{"/抽卡"}, srv.URL, nil)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go func() { _ = being.Run(ctx) }()

	// Occupy the single-writer main loop with a blocked LLM turn.
	being.Submit(Event{
		ID:              "long-1",
		Source:          "qq",
		Channel:         "qq:private:10001",
		Actor:           Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind:            "message",
		Content:         "帮我做个长任务",
		AddressedToSelf: true,
	})
	select {
	case <-prov.started:
	case <-time.After(2 * time.Second):
		t.Fatal("timed out waiting for main loop turn to start")
	}

	// Now submit /抽卡 from a group while the main loop is STILL blocked!
	being.Submit(Event{
		ID:              "slash-1",
		Source:          "qq",
		Channel:         "qq:group:1057020972",
		Actor:           Actor{ID: "20002", Name: "群友"},
		Kind:            "message",
		Content:         "/抽卡",
		AddressedToSelf: true,
	})

	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		if ch.count() >= 1 {
			break
		}
		time.Sleep(15 * time.Millisecond)
	}
	if ch.count() != 1 {
		t.Fatalf("expected /抽卡 to finish immediately while main loop is blocked, got sent=%d", ch.count())
	}
	close(prov.release)
}

func TestSlashFastPathForwardsMentions(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	ws, err := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	if err != nil {
		t.Fatal(err)
	}
	store, err := memory.OpenStore(cfg.DataDir)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{
			"handled":  true,
			"text":     "【换卡提议已发出】请确认。",
			"mentions": []string{"2337065837"},
		})
	}))
	defer srv.Close()

	being := NewBeing(cfg, nil, ws, store, nil)
	ch := &slashFakeChannel{}
	being.RegisterChannel(ch)
	being.RegisterSlashRoute([]string{"/交换"}, srv.URL, nil)

	being.ProcessBatch(context.Background(), []Event{{
		ID:              "ev-trade-1",
		Source:          "qq",
		Channel:         "qq:group:1057020972",
		Actor:           Actor{ID: "1703967297", Name: "Alice"},
		Kind:            "message",
		Content:         "/交换 COPY 29 11",
		PlatformMsgID:   "msg-trade-1",
		AddressedToSelf: true,
	}})

	if len(ch.sent) != 1 {
		t.Fatalf("expected 1 sent message, got %d", len(ch.sent))
	}
	if len(ch.sent[0].MentionIDs) != 1 || ch.sent[0].MentionIDs[0] != "2337065837" {
		t.Fatalf("expected MentionIDs=[2337065837], got %+v", ch.sent[0].MentionIDs)
	}
}

func TestSlashFastPathNoSpaceTolerance(t *testing.T) {
	cfg := config.Default()
	being := NewBeing(cfg, nil, nil, nil, nil)
	being.RegisterSlashRoute([]string{"/升星", "/卡", "/卡组", "/图鉴"}, "http://127.0.0.1:8935/slash", nil)

	for _, cmd := range []string{"/升星16", "/升星013", "/升星#16", "/图鉴2", "/卡44", "/卡组2", "/卡组 2"} {
		if _, ok := being.matchSlashRoute(cmd); !ok {
			t.Fatalf("expected %q to match slash route", cmd)
		}
	}
	for _, nonCmd := range []string{"/卡片", "/卡池", "/升星吗", "/抽图", "/觉醒6"} {
		if _, ok := being.matchSlashRoute(nonCmd); ok {
			t.Fatalf("did not expect %q to match slash route", nonCmd)
		}
	}
}
