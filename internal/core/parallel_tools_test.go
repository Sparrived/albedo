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
