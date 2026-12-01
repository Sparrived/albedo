package core

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"

	"github.com/Sparrived/albedo/internal/channel"
	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/memory"
)

type slashFakeChannel struct {
	sent []channel.OutgoingMessage
}

func (f *slashFakeChannel) Name() string { return "qq" }
func (f *slashFakeChannel) Send(_ context.Context, msg channel.OutgoingMessage) (string, error) {
	f.sent = append(f.sent, msg)
	return "m-slash-1", nil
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
