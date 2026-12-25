package core

import (
	"context"
	"encoding/json"
	"path/filepath"
	"strings"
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
	seenMsgs    [][]llm.Message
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
	copiedMsgs := append([]llm.Message(nil), req.Messages...)
	p.seenMsgs = append(p.seenMsgs, copiedMsgs)
	if p.seenSys == "" {
		p.seenSys = req.SystemPrompt
	}
	p.step++
	if p.step == 1 {
		// Step 1: disclose deferred "phone" group via Chinese alias
		return &llm.ChatResult{
			ToolCalls: []llm.ToolCall{{ID: "lt1", Name: "load_tools", Arguments: `{"groups":["手机"]}`}},
		}, nil
	}
	if p.step == 2 {
		// Step 2: invoke disclosed tool via call_extension without mutating req.Tools
		return &llm.ChatResult{
			ToolCalls: []llm.ToolCall{{ID: "pt1", Name: "call_extension", Arguments: `{"tool":"mcp_phone_tap","arguments":{}}`}},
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
	return ToolResult{Output: tc.Being.Tools.FormatGroupsSpec(matched, tc.ExcludedTools)}
}

type simpleCallExtStub struct {
	called []string
}

func (t *simpleCallExtStub) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{Type: "function", Function: llm.ToolFunction{Name: "call_extension"}}
}

func (t *simpleCallExtStub) Execute(ctx context.Context, tc *TurnContext, raw json.RawMessage) ToolResult {
	var args struct {
		Tool      string          `json:"tool"`
		Arguments json.RawMessage `json:"arguments"`
	}
	_ = json.Unmarshal(raw, &args)
	t.called = append(t.called, args.Tool)
	return tc.Being.Tools.Execute(ctx, tc, args.Tool, string(args.Arguments))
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
	extStub := &simpleCallExtStub{}
	being := NewBeing(cfg, prov, ws, store, nil)
	being.Tools.Register(&simpleLoadToolsStub{})
	being.Tools.Register(extStub)
	being.Tools.Register(&delayedReadTool{name: "web_search", delay: 0})
	being.Tools.RegisterDeferred("phone", "操控专属安卓手机", &delayedReadTool{name: "mcp_phone_tap", delay: 0})
	being.Tools.RegisterDeferred("browser", "无头浏览器交互", &delayedReadTool{name: "mcp_browser_open", delay: 0})

	// 1. Main turn: req.Tools stays 100% immutable across load_tools (preserving KV cache),
	// while load_tools discloses mcp_phone_tap schema in tool output and call_extension runs it.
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
	step1Msgs := prov.seenMsgs[1]
	sysPrompt := prov.seenSys
	prov.seenTools = nil
	prov.seenMsgs = nil
	prov.step = 99
	prov.mu.Unlock()

	if containsTool(step0, "mcp_phone_tap") || containsTool(step0, "mcp_browser_open") {
		t.Fatalf("step 0 should hide deferred MCP tools, got %v", step0)
	}
	if !containsTool(step0, "load_tools") || !containsTool(step0, "call_extension") || !containsTool(step0, "web_search") {
		t.Fatalf("step 0 should contain eager tools + load_tools + call_extension, got %v", step0)
	}
	if len(step0) != len(step1) {
		t.Fatalf("expected req.Tools to remain immutable across load_tools: step0=%v step1=%v", step0, step1)
	}
	for i := range step0 {
		if step0[i] != step1[i] {
			t.Fatalf("req.Tools drifted at index %d: step0=%v step1=%v", i, step0, step1)
		}
	}
	foundSpec := false
	for _, m := range step1Msgs {
		if m.Role == "tool" {
			if s, ok := m.Content.(string); ok && strings.Contains(s, "mcp_phone_tap") {
				foundSpec = true
			}
		}
	}
	if !foundSpec {
		t.Fatalf("expected load_tools output to disclose mcp_phone_tap spec")
	}
	if len(extStub.called) != 1 || extStub.called[0] != "mcp_phone_tap" {
		t.Fatalf("expected call_extension to invoke mcp_phone_tap, got %v", extStub.called)
	}
	if len(sysPrompt) == 0 {
		t.Fatal("expected non-empty system prompt")
	}

	// 2. Background spawn_task with ToolGroups=["browser"] mounts browser natively into
	// worker req.Tools (static across all steps of the subtask) without leaking unrequested groups.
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
	bgStep0Tools := prov.seenTools[0]
	bgStep0Msgs := prov.seenMsgs[0]
	prov.mu.Unlock()
	if !containsTool(bgStep0Tools, "mcp_browser_open") || containsTool(bgStep0Tools, "mcp_phone_tap") {
		t.Fatalf("expected worker req.Tools to mount requested browser group only, got %v", bgStep0Tools)
	}
	if len(bgStep0Msgs) == 0 {
		t.Fatal("expected worker step 0 user message")
	}
	bgUser, _ := bgStep0Msgs[0].Content.(string)
	if !strings.Contains(bgUser, "browser") || strings.Contains(bgUser, "mcp_phone_tap") {
		t.Fatalf("expected worker step 0 user prompt to note pre-mounted browser group only, got %q", bgUser)
	}
}
