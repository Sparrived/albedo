package tools_test

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/Sparrived/albedo/internal/channel"
	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/memory"
	"github.com/Sparrived/albedo/internal/sensor"
	"github.com/Sparrived/albedo/internal/tools"
)

type captureChannel struct {
	sent []channel.OutgoingMessage
}

func (c *captureChannel) Name() string { return "qq" }
func (c *captureChannel) Send(_ context.Context, msg channel.OutgoingMessage) (string, error) {
	c.sent = append(c.sent, msg)
	return "msg-1", nil
}

func TestSendMessagePersistsMediaJSONAndMemoryReadQueryFilters(t *testing.T) {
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

	being := core.NewBeing(cfg, nil, ws, store, nil)
	tools.RegisterBuiltin(being)
	ch := &captureChannel{}
	being.RegisterChannel(ch)

	// 1. send_message should persist image path into events.media_json
	imgDir := filepath.Join(cfg.HomeDir, "generated")
	_ = os.MkdirAll(imgDir, 0o755)
	imgPath := filepath.Join(imgDir, "test_out.png")
	_ = os.WriteFile(imgPath, []byte("\x89PNG\r\n\x1a\nfake"), 0o644)

	tc := &core.TurnContext{
		Being:          being,
		TriggerChannel: "qq:group:100",
		DirectTrigger:  true,
		AddressedTurn:  true,
		PartnerTurn:    true,
	}
	rawArgs, _ := json.Marshal(map[string]any{
		"text":   "画好啦！",
		"images": []string{"~/generated/test_out.png"},
	})
	res := being.Tools.Execute(context.Background(), tc, "send_message", string(rawArgs))
	if res.IsError {
		t.Fatalf("send_message failed: %s", res.Output)
	}
	evs, err := store.RecentChannelEvents("qq:group:100", 5)
	if err != nil || len(evs) != 1 {
		t.Fatalf("expected 1 persisted event, got %d err=%v", len(evs), err)
	}
	if !strings.Contains(evs[0].MediaJSON, "test_out.png") {
		t.Fatalf("expected MediaJSON to contain test_out.png, got %q", evs[0].MediaJSON)
	}

	// 2. memory_read with query should return only matching lines
	if err := ws.WriteNote("memory/people/acquaintances.md", "# 群友\n- **无妄生欢**: 爱健身\n- **suakitsu**: 舞萌玩家\n", false); err != nil {
		t.Fatal(err)
	}
	qArgs, _ := json.Marshal(map[string]any{
		"path":  "memory/people/acquaintances.md",
		"query": "suakitsu",
	})
	mres := being.Tools.Execute(context.Background(), tc, "memory_read", string(qArgs))
	if mres.IsError || !strings.Contains(mres.Output, "舞萌玩家") || strings.Contains(mres.Output, "无妄生欢") {
		t.Fatalf("unexpected filtered memory_read output: %q", mres.Output)
	}

	// 3. ParseFeedXML rejects HTML error/redirect pages clearly
	if _, err := sensor.ParseFeedXML("NASA APOD", []byte("<!doctype html><html><body>Moved</body></html>")); err == nil || !strings.Contains(err.Error(), "HTML") {
		t.Fatalf("expected clear HTML rejection error, got %v", err)
	}

	// 4. search_history with has_media=true returns persisted image paths directly
	shArgs, _ := json.Marshal(map[string]any{"channel": "qq:group:100", "has_media": true})
	shRes := being.Tools.Execute(context.Background(), tc, "search_history", string(shArgs))
	if shRes.IsError || !strings.Contains(shRes.Output, "test_out.png") {
		t.Fatalf("expected search_history has_media=true to include test_out.png, got %q", shRes.Output)
	}

	// 5. read_image supports batch paths in a single call
	img2Path := filepath.Join(imgDir, "test_out_2.png")
	_ = os.WriteFile(img2Path, []byte("\x89PNG\r\n\x1a\nfake2"), 0o644)
	riArgs, _ := json.Marshal(map[string]any{"paths": []string{"~/generated/test_out.png", "~/generated/test_out_2.png"}})
	riRes := being.Tools.Execute(context.Background(), tc, "read_image", string(riArgs))
	if riRes.IsError || len(riRes.ImagePaths) != 2 {
		t.Fatalf("expected 2 loaded images from batch read_image, got err=%v paths=%v out=%q", riRes.IsError, riRes.ImagePaths, riRes.Output)
	}
}

func TestLoadToolsAndCallExtensionEnforcesExclusions(t *testing.T) {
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

	being := core.NewBeing(cfg, nil, ws, store, nil)
	tools.RegisterBuiltin(being)

	// Cold builtin tools should be deferred out of eager DefinitionsFor(nil).
	eagerNames := make(map[string]bool)
	for _, d := range being.Tools.DefinitionsFor(nil) {
		eagerNames[d.Function.Name] = true
	}
	for _, expectedEager := range []string{"send_message", "load_tools", "call_extension", "read_image", "generate_image"} {
		if !eagerNames[expectedEager] {
			t.Fatalf("expected %q to be eager, got %v", expectedEager, eagerNames)
		}
	}
	for _, expectedDeferred := range []string{"file_read", "file_write", "watch_video", "browse_world_feed", "schedule_wake"} {
		if eagerNames[expectedDeferred] {
			t.Fatalf("expected %q to be deferred, not eager", expectedDeferred)
		}
	}

	tc := &core.TurnContext{
		Being:          being,
		TriggerChannel: "qq:private:10001",
		ExcludedTools:  map[string]bool{"send_message": true, "schedule_wake": true},
	}

	// 1. load_tools returns full JSON schema spec without exposing excluded tools.
	ltRes := being.Tools.Execute(context.Background(), tc, "load_tools", `{"groups":["文件","世界"]}`)
	if ltRes.IsError {
		t.Fatalf("load_tools failed: %s", ltRes.Output)
	}
	if !strings.Contains(ltRes.Output, "file_write") || !strings.Contains(ltRes.Output, "browse_world_feed") {
		t.Fatalf("expected disclosed specs for workspace and world, got %q", ltRes.Output)
	}
	if strings.Contains(ltRes.Output, "schedule_wake") {
		t.Fatalf("expected excluded tool schedule_wake to be filtered out of spec, got %q", ltRes.Output)
	}

	// 2. call_extension invokes deferred file_write and file_read cleanly.
	writeRes := being.Tools.Execute(context.Background(), tc, "call_extension", `{"tool":"file_write","arguments":{"path":"notes/hi.txt","content":"hello cache"}}`)
	if writeRes.IsError {
		t.Fatalf("call_extension(file_write) failed: %s", writeRes.Output)
	}
	readRes := being.Tools.Execute(context.Background(), tc, "call_extension", `{"tool":"file_read","arguments":{"path":"notes/hi.txt"}}`)
	if readRes.IsError || !strings.Contains(readRes.Output, "hello cache") {
		t.Fatalf("call_extension(file_read) unexpected result: err=%v out=%q", readRes.IsError, readRes.Output)
	}

	// 3. call_extension enforces ExcludedTools (cannot bypass worker restrictions).
	blocked := being.Tools.Execute(context.Background(), tc, "call_extension", `{"tool":"send_message","arguments":{"text":"bypass"}}`)
	if !strings.Contains(blocked.Output, "后台分身不能直接调用该工具") {
		t.Fatalf("expected excluded tool to be blocked via call_extension, got %q", blocked.Output)
	}
}
