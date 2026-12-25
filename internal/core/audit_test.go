package core_test

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

type spyTool struct {
	name string
	err  bool
}

func (s *spyTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        s.name,
			Description: "test spy tool",
			Parameters:  map[string]any{"type": "object", "properties": map[string]any{}},
		},
	}
}

func (s *spyTool) Execute(_ context.Context, _ *core.TurnContext, raw json.RawMessage) core.ToolResult {
	if s.err {
		return core.ToolResult{Output: "boom with Bearer super_secret_token_999", IsError: true}
	}
	return core.ToolResult{Output: "ok:" + string(raw)}
}

func TestAuditRecordsMainTurnToolsRedactionAndErrors(t *testing.T) {
	extArgs, _ := json.Marshal(map[string]any{
		"tool":      "spy_deferred",
		"arguments": map[string]any{"api_key": "topsecret-xyz", "q": "hello"},
	})
	sendArgs, _ := json.Marshal(map[string]any{
		"channel": "qq:private:10001",
		"text":    "查好啦",
	})

	prov := &scriptProvider{replies: []*llm.ChatResult{
		{
			Content: "先查扩展工具顺便触发一次错误",
			Usage:   llm.Usage{PromptTokens: 500, CompletionTokens: 80, TotalTokens: 580, PromptTokensDetails: &llm.PromptTokensDetails{CachedTokens: 200}},
			ToolCalls: []llm.ToolCall{
				{ID: "tc-1", Name: "call_extension", Arguments: string(extArgs)},
				{ID: "tc-2", Name: "spy_fail", Arguments: `{"token":"secret-tok"}`},
			},
		},
		{
			Content: "回复主人",
			Usage:   llm.Usage{PromptTokens: 600, CompletionTokens: 40, TotalTokens: 640, PromptTokensDetails: &llm.PromptTokensDetails{CachedTokens: 450}},
			ToolCalls: []llm.ToolCall{
				{ID: "tc-3", Name: "send_message", Arguments: string(sendArgs)},
			},
		},
	}}

	being, _ := newTestBeing(t, prov)
	being.Tools.RegisterDeferred("testgrp", "test deferred group", &spyTool{name: "spy_deferred"})
	being.Tools.Register(&spyTool{name: "spy_fail", err: true})

	being.ProcessBatch(context.Background(), []core.Event{{
		ID:              "ev-audit-1",
		Source:          "qq",
		Channel:         "qq:private:10001",
		Actor:           core.Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind:            "message",
		Content:         "帮我测试审计记录",
		AddressedToSelf: true,
		Timestamp:       time.Now().UTC(),
	}})

	turns, err := being.Store.QueryAuditTurns(memory.AuditTurnFilter{Channel: "qq:private:10001", Limit: 10})
	if err != nil || len(turns) != 1 {
		t.Fatalf("expected 1 audit turn, got %d err=%v", len(turns), err)
	}
	turn := turns[0]
	if turn.Status != "ok" || turn.Steps != 2 || turn.ToolCount != 3 || turn.SentCount != 1 {
		t.Fatalf("unexpected turn summary: %+v", turn)
	}
	if turn.TotalTokens != 1220 || turn.CachedTokens != 650 {
		t.Fatalf("unexpected turn token totals: total=%d cached=%d", turn.TotalTokens, turn.CachedTokens)
	}
	if !strings.Contains(turn.ToolsJSON, "ext:spy_deferred") {
		t.Fatalf("expected resolved ext tool in tools_json, got %s", turn.ToolsJSON)
	}

	calls, err := being.Store.QueryAuditToolCalls(memory.AuditToolCallFilter{TraceID: turn.TraceID, Limit: 10})
	if err != nil || len(calls) != 3 {
		t.Fatalf("expected 3 tool calls, got %d err=%v", len(calls), err)
	}
	// Query returns newest-first; trace replay returns chronological order.
	tr, err := being.Store.GetAuditTrace(turn.TraceID)
	if err != nil {
		t.Fatalf("GetAuditTrace: %v", err)
	}
	if len(tr.ToolCalls) != 3 {
		t.Fatalf("expected 3 trace tool calls, got %d", len(tr.ToolCalls))
	}

	c0 := tr.ToolCalls[0]
	if c0.ToolName != "call_extension" || c0.ResolvedTool != "spy_deferred" || c0.ToolGroup != "testgrp" {
		t.Fatalf("unexpected extension call audit: %+v", c0)
	}
	if strings.Contains(c0.ArgumentsJSON, "topsecret-xyz") || !strings.Contains(c0.ArgumentsJSON, "[REDACTED]") {
		t.Fatalf("expected api_key redacted in tool args: %s", c0.ArgumentsJSON)
	}

	c1 := tr.ToolCalls[1]
	if !c1.IsError || c1.Status != "error" || c1.ResolvedTool != "spy_fail" {
		t.Fatalf("expected error tool call audit: %+v", c1)
	}
	if strings.Contains(c1.ArgumentsJSON, "secret-tok") || strings.Contains(c1.OutputText, "super_secret_token_999") {
		t.Fatalf("expected secrets redacted in fail call args/out: args=%s out=%s", c1.ArgumentsJSON, c1.OutputText)
	}

	c2 := tr.ToolCalls[2]
	if c2.ResolvedTool != "send_message" || !c2.EndTurn || c2.Step != 1 {
		t.Fatalf("unexpected send_message audit: %+v", c2)
	}

	// Verify 2 llm/chat_call audit events are linked to the same trace.
	llmEvents := 0
	for _, ev := range tr.Events {
		if ev.Category == "llm" && ev.Action == "chat_call" {
			llmEvents++
		}
	}
	if llmEvents != 2 {
		t.Fatalf("expected 2 llm/chat_call audit events, got %d", llmEvents)
	}
}

func TestAuditCorrelatesSubtaskAndSlashTrace(t *testing.T) {
	// 1. Verify subtask links back to parent/root trace IDs.
	prov := &scriptProvider{replies: []*llm.ChatResult{
		{
			Content: "后台查询完成",
			Usage:   llm.Usage{PromptTokens: 200, CompletionTokens: 30, TotalTokens: 230},
			ToolCalls: []llm.ToolCall{
				{ID: "sub-1", Name: "spy_sub", Arguments: `{"k":"v"}`},
			},
		},
		{
			Content: "总结：已查到结果",
			Usage:   llm.Usage{PromptTokens: 250, CompletionTokens: 20, TotalTokens: 270},
		},
	}}
	being, _ := newTestBeing(t, prov)
	being.Tools.Register(&spyTool{name: "spy_sub"})

	rootTrace := being.NewTraceID("turn")
	being.RecordAuditTurn(memory.AuditTurn{
		TraceID:     rootTrace,
		RootTraceID: rootTrace,
		Kind:        "turn",
		Channel:     "qq:group:999",
		Status:      "ok",
		StartedAt:   time.Now().UTC().Add(-time.Second),
		EndedAt:     time.Now().UTC(),
	})

	if !being.AcquireBackgroundSlot() {
		t.Fatal("failed to acquire background slot")
	}
	being.RunBackgroundTask(core.BackgroundTaskRequest{
		TaskID:         "task-audit-1",
		Goal:           "测试后台任务链路追踪",
		TargetChannel:  "qq:group:999",
		TriggerActor:   "临雀",
		TriggerActorID: "10001",
		ParentTraceID:  rootTrace,
		RootTraceID:    rootTrace,
	})

	tr, err := being.Store.GetAuditTrace("task-audit-1")
	if err != nil {
		t.Fatalf("GetAuditTrace(task-audit-1): %v", err)
	}
	if tr.RootTraceID != rootTrace {
		t.Fatalf("expected root trace %q, got %q", rootTrace, tr.RootTraceID)
	}
	if len(tr.Turns) != 2 {
		t.Fatalf("expected 2 turns (parent + subtask), got %d", len(tr.Turns))
	}
	if len(tr.ToolCalls) != 1 || tr.ToolCalls[0].Runner != "subtask" || tr.ToolCalls[0].ResolvedTool != "spy_sub" {
		t.Fatalf("expected 1 subtask tool call, got %+v", tr.ToolCalls)
	}

	// 2. Verify slash fast-path propagates X-Albedo-Trace-Id and writes slash audit records.
	var mu sync.Mutex
	var gotTraceHeader, gotRootHeader string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		gotTraceHeader = r.Header.Get("X-Albedo-Trace-Id")
		gotRootHeader = r.Header.Get("X-Albedo-Root-Trace-Id")
		mu.Unlock()
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"handled":true,"text":"抽卡成功！"}`))
	}))
	defer srv.Close()

	being.RegisterSlashRoute([]string{"/抽卡"}, srv.URL, nil)
	being.ProcessBatch(context.Background(), []core.Event{{
		ID:              "ev-slash-1",
		Source:          "qq",
		Channel:         "qq:group:999",
		Actor:           core.Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind:            "message",
		Content:         "/抽卡",
		AddressedToSelf: true,
		Timestamp:       time.Now().UTC(),
	}})

	mu.Lock()
	th, rh := gotTraceHeader, gotRootHeader
	mu.Unlock()
	if !strings.HasPrefix(th, "slash-") || th != rh {
		t.Fatalf("expected X-Albedo-Trace-Id slash-* header propagated, got trace=%q root=%q", th, rh)
	}
	slashTurns, err := being.Store.QueryAuditTurns(memory.AuditTurnFilter{Kind: "slash", Limit: 5})
	if err != nil || len(slashTurns) != 1 || slashTurns[0].TraceID != th || slashTurns[0].Status != "ok" {
		t.Fatalf("expected 1 ok slash audit turn matching %q, got %+v err=%v", th, slashTurns, err)
	}
}

func TestAuditDisabledSwitchSkipsPersistence(t *testing.T) {
	prov := &scriptProvider{replies: []*llm.ChatResult{{Content: "quiet"}}}
	being, _ := newTestBeing(t, prov)
	disabled := false
	being.Config.Audit.Enabled = &disabled

	being.ProcessBatch(context.Background(), []core.Event{{
		ID:              "ev-off-1",
		Source:          "qq",
		Channel:         "qq:private:10001",
		Actor:           core.Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind:            "message",
		Content:         "关闭审计测试",
		AddressedToSelf: true,
		Timestamp:       time.Now().UTC(),
	}})

	turns, err := being.Store.QueryAuditTurns(memory.AuditTurnFilter{Limit: 10})
	if err != nil || len(turns) != 0 {
		t.Fatalf("expected 0 audit turns when audit disabled, got %d err=%v", len(turns), err)
	}
	evs, err := being.Store.QueryAuditEvents(memory.AuditEventFilter{Limit: 10})
	if err != nil || len(evs) != 0 {
		t.Fatalf("expected 0 audit events when audit disabled, got %d err=%v", len(evs), err)
	}
}
