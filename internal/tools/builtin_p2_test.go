package tools_test

import (
	"bytes"
	"context"
	"encoding/json"
	"image"
	"image/color"
	"image/gif"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/Sparrived/albedo/internal/channel"
	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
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

type dummyBrowserTool struct{}

func (d *dummyBrowserTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{Type: "function", Function: llm.ToolFunction{Name: "mcp_browser_open"}}
}
func (d *dummyBrowserTool) Execute(_ context.Context, _ *core.TurnContext, _ json.RawMessage) core.ToolResult {
	return core.ToolResult{Output: "ok"}
}

func TestMemoryReadMultiTermAndWebFetchQueryAndBrowserHint(t *testing.T) {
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
	being.Tools.RegisterDeferred("browser", "浏览器", &dummyBrowserTool{})

	if err := ws.WriteNote("skills/portraits.md", "- Yuki: 银白长发\n- 柚子: 金橙卷发\n- 卡咔: 茶棕狐耳\n", false); err != nil {
		t.Fatal(err)
	}
	tc := &core.TurnContext{
		Being:          being,
		TriggerChannel: "qq:group:100",
		Runner:         "subtask",
	}

	// 1. memory_read supports "|" OR multi-term query and reports missing sub-terms.
	mres := being.Tools.Execute(context.Background(), tc, "memory_read", `{"path":"skills/portraits.md","query":"Yuki|柚子|前前前世"}`)
	if mres.IsError || !strings.Contains(mres.Output, "银白长发") || !strings.Contains(mres.Output, "金橙卷发") || !strings.Contains(mres.Output, "前前前世") {
		t.Fatalf("unexpected multi-term memory_read output: %q", mres.Output)
	}

	// 2. web_fetch strips nav boilerplate and filters by query.
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/guide":
			w.Header().Set("Content-Type", "text/html; charset=utf-8")
			_, _ = w.Write([]byte(`<html><body><nav>Home Store Community Support</nav><main><p>Intro paragraph about general gameplay mechanics and controls.</p><p>Coat Guy Void Ending requires feeding 7 corpses total to unlock the achievement.</p><p>Another unrelated section about audio settings and graphics options in the menu.</p></main><footer>Copyright 2026</footer></body></html>`))
		case "/blocked":
			w.WriteHeader(http.StatusForbidden)
			_, _ = w.Write([]byte(`<html><body>Just a moment... Cloudflare</body></html>`))
		}
	}))
	defer srv.Close()

	fArgs, _ := json.Marshal(map[string]any{"url": srv.URL + "/guide", "query": "Coat Guy|Void"})
	fres := being.Tools.Execute(context.Background(), tc, "web_fetch", string(fArgs))
	if fres.IsError || !strings.Contains(fres.Output, "7 corpses") || strings.Contains(fres.Output, "Copyright 2026") {
		t.Fatalf("unexpected filtered web_fetch output: %q", fres.Output)
	}

	// 3. web_fetch on 403 emits actionable browser fallback hint (both before & after browser preload).
	bArgs, _ := json.Marshal(map[string]any{"url": srv.URL + "/blocked"})
	bres1 := being.Tools.Execute(context.Background(), tc, "web_fetch", string(bArgs))
	if !strings.Contains(bres1.Output, `load_tools(groups=["browser"])`) {
		t.Fatalf("expected load_tools browser hint when not preloaded, got: %q", bres1.Output)
	}
	tc.LoadedGroups = map[string]bool{"browser": true}
	bres2 := being.Tools.Execute(context.Background(), tc, "web_fetch", string(bArgs))
	if !strings.Contains(bres2.Output, "mcp_browser_open") || strings.Contains(bres2.Output, "load_tools") {
		t.Fatalf("expected direct mcp_browser_open hint when browser preloaded, got: %q", bres2.Output)
	}

	// 4. read_image accepts temporary images created in os.TempDir().
	tmpImg := filepath.Join(os.TempDir(), "albedo_test_read_tmp.png")
	_ = os.WriteFile(tmpImg, []byte("\x89PNG\r\n\x1a\nfake"), 0o644)
	defer os.Remove(tmpImg)
	riArgs, _ := json.Marshal(map[string]any{"path": tmpImg})
	riRes := being.Tools.Execute(context.Background(), tc, "read_image", string(riArgs))
	if riRes.IsError || len(riRes.ImagePaths) != 1 {
		t.Fatalf("expected read_image to allow temp dir image, got err=%v out=%q", riRes.IsError, riRes.Output)
	}

	// 5. read_image explicitly warns when reading an animated GIF (even if named .png).
	pal := color.Palette{color.RGBA{255, 255, 255, 255}, color.RGBA{0, 200, 100, 255}}
	gf1 := image.NewPaletted(image.Rect(0, 0, 20, 20), pal)
	gf2 := image.NewPaletted(image.Rect(0, 0, 20, 20), pal)
	var gifBuf bytes.Buffer
	if err := gif.EncodeAll(&gifBuf, &gif.GIF{Image: []*image.Paletted{gf1, gf2}, Delay: []int{15, 15}}); err != nil {
		t.Fatal(err)
	}
	tmpGIF := filepath.Join(os.TempDir(), "albedo_test_anim_disguised.png")
	_ = os.WriteFile(tmpGIF, gifBuf.Bytes(), 0o644)
	defer os.Remove(tmpGIF)
	gifArgs, _ := json.Marshal(map[string]any{"path": tmpGIF})
	gifRes := being.Tools.Execute(context.Background(), tc, "read_image", string(gifArgs))
	if gifRes.IsError || !strings.Contains(gifRes.Output, "GIF 动图") || !strings.Contains(gifRes.Output, "2帧") {
		t.Fatalf("expected animated GIF warning in read_image output, got err=%v out=%q", gifRes.IsError, gifRes.Output)
	}
}

func TestSearchHistoryAroundSeqTimeRangeAndOR(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	cfg.Timezone = "Asia/Shanghai"
	ws, err := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	if err != nil {
		t.Fatal(err)
	}
	store, err := memory.OpenStore(cfg.DataDir)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()

	loc := cfg.Location()
	for _, ev := range []memory.HistoryEntry{
		{ID: "h-1", Source: "qq", Channel: "qq:group:1057", Role: "user", ActorID: "u1", ActorName: "临雀", Kind: "message", Content: "月白，假如AI御三家必须要出局一个，你觉得谁会出局", Timestamp: time.Date(2026, 12, 6, 16, 21, 35, 250_000_000, loc)},
		{ID: "h-2", Source: "qq", Channel: "qq:group:1057", Role: "assistant", ActorID: "self", ActorName: "月白", Kind: "message", Content: "硬要选一个的话感觉会是 Claude 吧，踢掉它整体损失最小喵", Timestamp: time.Date(2026, 12, 6, 16, 21, 52, 0, loc)},
		{ID: "h-3", Source: "qq", Channel: "qq:group:9999", Role: "user", ActorID: "u2", ActorName: "路人", Kind: "message", Content: "隔壁群讨论出局", Timestamp: time.Date(2026, 12, 6, 16, 22, 0, 0, loc)},
		{ID: "h-4", Source: "qq", Channel: "qq:group:1057", Role: "assistant", ActorID: "self", ActorName: "月白", Kind: "message", Content: "今天也聊到 Claude 写代码很厉害喵", Timestamp: time.Date(2026, 12, 29, 11, 48, 27, 0, loc)},
	} {
		if err := store.AppendEvent(ev); err != nil {
			t.Fatalf("AppendEvent(%s): %v", ev.ID, err)
		}
	}

	being := core.NewBeing(cfg, nil, ws, store, nil)
	tools.RegisterBuiltin(being)
	tc := &core.TurnContext{Being: being, TriggerChannel: "qq:group:1057"}

	// 1. OR query finds h-1 and prints its #seq.
	orArgs, _ := json.Marshal(map[string]any{
		"channel": "qq:group:1057",
		"query":   "倒闭|退出市场|出局",
	})
	orRes := being.Tools.Execute(context.Background(), tc, "search_history", string(orArgs))
	if orRes.IsError || !strings.Contains(orRes.Output, "[#1 |") || !strings.Contains(orRes.Output, "必须要出局") {
		t.Fatalf("unexpected OR search output: err=%v out=%q", orRes.IsError, orRes.Output)
	}

	// 2. around_seq=1 pulls chronological context including 月白's reply right after h-1.
	ctxArgs, _ := json.Marshal(map[string]any{
		"channel":    "qq:group:1057",
		"around_seq": 1,
		"limit":      6,
	})
	ctxRes := being.Tools.Execute(context.Background(), tc, "search_history", string(ctxArgs))
	if ctxRes.IsError || !strings.Contains(ctxRes.Output, "[#1 |") || !strings.Contains(ctxRes.Output, "[#2 |") || !strings.Contains(ctxRes.Output, "硬要选一个的话感觉会是 Claude") {
		t.Fatalf("unexpected around_seq output: err=%v out=%q", ctxRes.IsError, ctxRes.Output)
	}
	if strings.Index(ctxRes.Output, "[#1 |") > strings.Index(ctxRes.Output, "[#2 |") {
		t.Fatalf("expected chronological order in around_seq output: %q", ctxRes.Output)
	}

	// 3. around_seq respects channel filter when mismatched.
	mismatchArgs, _ := json.Marshal(map[string]any{
		"channel":    "qq:group:9999",
		"around_seq": 1,
	})
	mismatchRes := being.Tools.Execute(context.Background(), tc, "search_history", string(mismatchArgs))
	if mismatchRes.IsError || !strings.Contains(mismatchRes.Output, "没有找到相关历史记录") {
		t.Fatalf("expected empty result on mismatched channel, got err=%v out=%q", mismatchRes.IsError, mismatchRes.Output)
	}

	// 4. after / before date-only and minute-precision bounds isolate Dec 6 without Dec 29.
	dateArgs, _ := json.Marshal(map[string]any{
		"channel": "qq:group:1057",
		"after":   "2026-12-06",
		"before":  "2026-12-06",
	})
	dateRes := being.Tools.Execute(context.Background(), tc, "search_history", string(dateArgs))
	if dateRes.IsError || !strings.Contains(dateRes.Output, "[#1 |") || !strings.Contains(dateRes.Output, "[#2 |") || strings.Contains(dateRes.Output, "2026-12-29") {
		t.Fatalf("unexpected date-only range output: err=%v out=%q", dateRes.IsError, dateRes.Output)
	}

	minArgs, _ := json.Marshal(map[string]any{
		"channel": "qq:group:1057",
		"after":   "2026-12-06 16:21",
		"before":  "2026-12-06 16:21",
		"query":   "Claude",
	})
	minRes := being.Tools.Execute(context.Background(), tc, "search_history", string(minArgs))
	if minRes.IsError || !strings.Contains(minRes.Output, "[#2 |") || strings.Contains(minRes.Output, "[#4 |") {
		t.Fatalf("unexpected minute-range query output: err=%v out=%q", minRes.IsError, minRes.Output)
	}

	// 5. Invalid time format and inverted bounds return clear errors.
	badArgs, _ := json.Marshal(map[string]any{"after": "not-a-date"})
	badRes := being.Tools.Execute(context.Background(), tc, "search_history", string(badArgs))
	if !badRes.IsError || !strings.Contains(badRes.Output, "时间格式无效") {
		t.Fatalf("expected invalid time format error, got err=%v out=%q", badRes.IsError, badRes.Output)
	}

	revArgs, _ := json.Marshal(map[string]any{"after": "2026-12-10", "before": "2026-12-06"})
	revRes := being.Tools.Execute(context.Background(), tc, "search_history", string(revArgs))
	if !revRes.IsError || !strings.Contains(revRes.Output, "时间范围无效") {
		t.Fatalf("expected reversed range error, got err=%v out=%q", revRes.IsError, revRes.Output)
	}
}
