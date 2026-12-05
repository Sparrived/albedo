package core

import (
	"context"
	"encoding/json"
	"path/filepath"
	"sync"
	"testing"
	"time"

	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

type delayedReadTool struct {
	name  string
	delay time.Duration
}

func (t *delayedReadTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{Type: "function", Function: llm.ToolFunction{Name: t.name}}
}

func (t *delayedReadTool) Execute(_ context.Context, _ *TurnContext, raw json.RawMessage) ToolResult {
	time.Sleep(t.delay)
	return ToolResult{Output: t.name + ":" + string(raw)}
}

func TestExecuteToolBatchRunsReadOnlyCallsConcurrentlyInOrder(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	ws, _ := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	store, _ := memory.OpenStore(cfg.DataDir)
	defer store.Close()

	being := NewBeing(cfg, nil, ws, store, nil)
	being.Tools.Register(&delayedReadTool{name: "web_search", delay: 90 * time.Millisecond})
	being.Tools.Register(&delayedReadTool{name: "web_fetch", delay: 90 * time.Millisecond})

	calls := []llm.ToolCall{
		{ID: "1", Name: "web_search", Arguments: `{"q":"a"}`},
		{ID: "2", Name: "web_fetch", Arguments: `{"u":"b"}`},
		{ID: "3", Name: "web_search", Arguments: `{"q":"c"}`},
	}

	results, dur := being.executeToolBatch(context.Background(), &TurnContext{Being: being}, calls, nil)
	if dur >= 220*time.Millisecond {
		t.Fatalf("expected 3 x 90ms read-only tools to run concurrently (<220ms), took %v", dur)
	}
	if len(results) != 3 || results[0].Output != `web_search:{"q":"a"}` || results[1].Output != `web_fetch:{"u":"b"}` || results[2].Output != `web_search:{"q":"c"}` {
		t.Fatalf("expected ordered results, got %+v", results)
	}
}

type workerFallbackProvider struct {
	mu     sync.Mutex
	models []string
}

func (p *workerFallbackProvider) Chat(_ context.Context, req llm.ChatRequest) (*llm.ChatResult, error) {
	p.mu.Lock()
	p.models = append(p.models, req.Model)
	p.mu.Unlock()
	if req.Model == "task_worker" {
		return nil, &llm.Error{Code: "UPSTREAM_ERROR", StatusCode: 400, Message: "task task_worker is not configured"}
	}
	return &llm.ChatResult{Content: "背景任务已完成"}, nil
}

func (p *workerFallbackProvider) GenerateImage(_ context.Context, _ llm.ImageRequest) (*llm.ImageResult, error) {
	return nil, nil
}

func TestWorkerTaskFallsBackToChatTaskWhenUnbound(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	cfg.LLM.ChatTask = "response_generate"
	cfg.LLM.WorkerTask = "task_worker"
	ws, _ := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	store, _ := memory.OpenStore(cfg.DataDir)
	defer store.Close()

	prov := &workerFallbackProvider{}
	being := NewBeing(cfg, prov, ws, store, nil)
	if !being.AcquireBackgroundSlot() {
		t.Fatal("expected free slot")
	}
	being.RunBackgroundTask(BackgroundTaskRequest{
		TaskID:        "w-fb-1",
		Goal:          "test fallback",
		TargetChannel: "internal",
		MaxSteps:      2,
	})

	prov.mu.Lock()
	got := append([]string(nil), prov.models...)
	prov.mu.Unlock()
	if len(got) != 2 || got[0] != "task_worker" || got[1] != "response_generate" {
		t.Fatalf("expected probe task_worker then fallback response_generate, got %v", got)
	}
}

type disclosureCaptureProvider struct {
	mu          sync.Mutex
	seenTools   [][]string
	seenSys     string
	step        int
	workerSteps int
}

func (p *disclosureCaptureProvider) Chat(_ context.Context, req llm.ChatRequest) (*llm.ChatResult, error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	names := make([]string, 0, len(req.Tools))
	for _, td := range req.Tools {
		names = append(names, td.Function.Name)
	}
	p.seenTools = append(p.seenTools, names)
	if p.seenSys == "" {
		p.seenSys = req.SystemPrompt
	}
	p.step++
	if p.step == 1 {
		// Step 1: load deferred "phone" group via Chinese alias
		return &llm.ChatResult{
			ToolCalls: []llm.ToolCall{{ID: "lt1", Name: "load_tools", Arguments: `{"groups":["手机"]}`}},
		}, nil
	}
	if p.step == 2 {
		// Step 2: invoke newly revealed mcp_phone_tap
		return &llm.ChatResult{
			ToolCalls: []llm.ToolCall{{ID: "pt1", Name: "mcp_phone_tap", Arguments: `{}`}},
		}, nil
	}
	return &llm.ChatResult{Content: "done"}, nil
}

func (p *disclosureCaptureProvider) GenerateImage(_ context.Context, _ llm.ImageRequest) (*llm.ImageResult, error) {
	return nil, nil
}

type simpleLoadToolsStub struct{}

func (t *simpleLoadToolsStub) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{Type: "function", Function: llm.ToolFunction{Name: "load_tools"}}
}

func (t *simpleLoadToolsStub) Execute(_ context.Context, tc *TurnContext, raw json.RawMessage) ToolResult {
	var args struct {
		Groups []string `json:"groups"`
	}
	_ = json.Unmarshal(raw, &args)
	matched, _ := tc.Being.Tools.ResolveGroupNames(args.Groups)
	for _, g := range matched {
		tc.LoadedGroups[g] = true
	}
	return ToolResult{Output: "loaded"}
}

func TestProgressiveToolDisclosureLoadToolsAndSpawnTaskPreload(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	ws, _ := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	store, _ := memory.OpenStore(cfg.DataDir)
	defer store.Close()

	prov := &disclosureCaptureProvider{}
	being := NewBeing(cfg, prov, ws, store, nil)
	being.Tools.Register(&simpleLoadToolsStub{})
	being.Tools.Register(&delayedReadTool{name: "web_search", delay: 0})
	being.Tools.RegisterDeferred("phone", "操控专属安卓手机", &delayedReadTool{name: "mcp_phone_tap", delay: 0})
	being.Tools.RegisterDeferred("browser", "无头浏览器交互", &delayedReadTool{name: "mcp_browser_open", delay: 0})

	// 1. Main turn: step 0 hides deferred tools; after load_tools(["手机"]), step 1 reveals mcp_phone_tap only.
	being.ProcessBatch(context.Background(), []Event{{
		ID:              "disc-1",
		Source:          "qq",
		Channel:         "qq:private:10001",
		Actor:           Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind:            "message",
		Content:         "帮我看下手机",
		AddressedToSelf: true,
		Timestamp:       time.Now().UTC(),
	}})

	prov.mu.Lock()
	if len(prov.seenTools) < 2 {
		prov.mu.Unlock()
		t.Fatalf("expected >=2 LLM steps, got %d", len(prov.seenTools))
	}
	step0 := prov.seenTools[0]
	step1 := prov.seenTools[1]
	sysPrompt := prov.seenSys
	prov.seenTools = nil
	prov.step = 99
	prov.mu.Unlock()

	if containsTool(step0, "mcp_phone_tap") || containsTool(step0, "mcp_browser_open") {
		t.Fatalf("step 0 should hide deferred MCP tools, got %v", step0)
	}
	if !containsTool(step0, "load_tools") || !containsTool(step0, "web_search") {
		t.Fatalf("step 0 should contain eager tools + load_tools, got %v", step0)
	}
	if !containsTool(step1, "mcp_phone_tap") || containsTool(step1, "mcp_browser_open") {
		t.Fatalf("step 1 should reveal phone group only, got %v", step1)
	}
	if !containsTool([]string{sysPrompt}, sysPrompt) || len(sysPrompt) == 0 {
		t.Fatal("expected non-empty system prompt")
	}

	// 2. Background spawn_task with ToolGroups=["browser"] preloads browser on step 0 without needing load_tools!
	if !being.AcquireBackgroundSlot() {
		t.Fatal("expected free background slot")
	}
	being.RunBackgroundTask(BackgroundTaskRequest{
		TaskID:        "disc-bg-1",
		Goal:          "打开网页看看",
		TargetChannel: "internal",
		ToolGroups:    []string{"browser"},
		MaxSteps:      2,
	})
	prov.mu.Lock()
	bgStep0 := prov.seenTools[0]
	prov.mu.Unlock()
	if !containsTool(bgStep0, "mcp_browser_open") || containsTool(bgStep0, "mcp_phone_tap") {
		t.Fatalf("expected worker step 0 to preload browser only, got %v", bgStep0)
	}
}
