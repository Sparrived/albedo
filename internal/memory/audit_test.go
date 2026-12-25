package memory

import (
	"encoding/json"
	"strings"
	"testing"
	"time"
)

func TestAuditRedactionAndSanitization(t *testing.T) {
	raw := `{"api_key":"secret-123","nested":{"authorization":"Bearer abcdef12345678","dsn":"postgres://user:superpass@127.0.0.1:5432/albedo"},"prompt_tokens":1200,"cached_tokens":800,"total_tokens":1500,"note":"use sk-1234567890abcdef1234 please"}`
	sanitized := SanitizeAuditJSON(raw, 4096, "{}")

	var out map[string]any
	if err := json.Unmarshal([]byte(sanitized), &out); err != nil {
		t.Fatalf("SanitizeAuditJSON produced invalid JSON: %v (%s)", err, sanitized)
	}
	if out["api_key"] != "[REDACTED]" {
		t.Fatalf("api_key not redacted: %v", out["api_key"])
	}
	nested := out["nested"].(map[string]any)
	if nested["authorization"] != "[REDACTED]" || nested["dsn"] != "[REDACTED]" {
		t.Fatalf("nested secrets not redacted: %+v", nested)
	}
	if int(out["prompt_tokens"].(float64)) != 1200 || int(out["cached_tokens"].(float64)) != 800 || int(out["total_tokens"].(float64)) != 1500 {
		t.Fatalf("token metrics must NOT be redacted: %+v", out)
	}
	if strings.Contains(out["note"].(string), "1234567890") {
		t.Fatalf("inline sk- key not redacted: %v", out["note"])
	}

	// Dirty NUL + invalid UTF-8 + oversized JSON must still produce valid bounded JSON.
	big := `{"msg":"hello` + "\x00" + string([]byte{0xff, 0xfe}) + strings.Repeat("月白", 600) + `"}`
	bounded := SanitizeAuditJSON(big, 256, "{}")
	if !json.Valid([]byte(bounded)) {
		t.Fatalf("bounded JSON invalid: %s", bounded)
	}
	if strings.ContainsRune(bounded, 0) {
		t.Fatalf("NUL byte leaked into sanitized JSON")
	}

	// Free-form text redaction.
	txt := SanitizeAuditText("Authorization: Bearer tok_abcdefgh12345 postgres://albedo:mysecret@db/albedo", 256)
	if strings.Contains(txt, "tok_abcdefgh12345") || strings.Contains(txt, "mysecret") {
		t.Fatalf("text redaction failed: %q", txt)
	}
}

func TestAuditStoreSQLiteCRUDTraceStatsAndPrune(t *testing.T) {
	store, err := OpenStore(t.TempDir())
	if err != nil {
		t.Fatalf("OpenStore: %v", err)
	}
	defer store.Close()

	base := time.Date(2026, 12, 24, 10, 0, 0, 0, time.UTC)

	// Root foreground turn + child subtask turn sharing root_trace_id.
	if err := store.UpsertAuditTurn(AuditTurn{
		TraceID:         "turn-1",
		RootTraceID:     "turn-1",
		Kind:            "turn",
		Source:          "qq",
		TriggerKind:     "message",
		Channel:         "qq:group:100",
		ActorID:         "u1",
		ActorName:       "临雀",
		IsMaster:        true,
		TriggerEventIDs: `["ev-1"]`,
		TriggerSummary:  "帮我查资料",
		Model:           "response_generate",
		Status:          "ok",
		Steps:           2,
		ToolCount:       2,
		ToolsJSON:       `["web_search","spawn_task"]`,
		SentCount:       1,
		PromptTokens:    1000,
		CachedTokens:    600,
		TotalTokens:     1200,
		LLMMs:           500,
		ToolMs:          300,
		ElapsedMs:       820,
		StartedAt:       base,
		EndedAt:         base.Add(820 * time.Millisecond),
	}); err != nil {
		t.Fatalf("UpsertAuditTurn root: %v", err)
	}

	if err := store.UpsertAuditTurn(AuditTurn{
		TraceID:        "task-1",
		ParentTraceID:  "turn-1",
		RootTraceID:    "turn-1",
		Kind:           "subtask",
		Source:         "job",
		TriggerKind:    "spawn_task",
		Channel:        "qq:group:100",
		ActorID:        "u1",
		ActorName:      "临雀",
		Model:          "task_worker",
		Status:         "ok",
		Steps:          1,
		ToolCount:      1,
		ToolsJSON:      `["ext:mcp_browser_open"]`,
		PromptTokens:   400,
		CachedTokens:   100,
		TotalTokens:    500,
		ElapsedMs:      400,
		StartedAt:      base.Add(2 * time.Second),
		EndedAt:        base.Add(2400 * time.Millisecond),
	}); err != nil {
		t.Fatalf("UpsertAuditTurn child: %v", err)
	}

	// Tool calls (one ok, one error, one old for prune test).
	if err := store.AppendAuditToolCall(AuditToolCall{
		TraceID:       "turn-1",
		RootTraceID:   "turn-1",
		Runner:        "main",
		Step:          0,
		CallIndex:     0,
		ToolName:      "web_search",
		ResolvedTool:  "web_search",
		ToolGroup:     "core",
		Channel:       "qq:group:100",
		ActorID:       "u1",
		ActorName:     "临雀",
		IsMaster:      true,
		ArgumentsJSON: `{"query":"albedo"}`,
		OutputText:    "hit 1",
		OutputBytes:   5,
		Status:        "ok",
		Concurrent:    true,
		DurationMs:    120,
		StartedAt:     base.Add(100 * time.Millisecond),
	}); err != nil {
		t.Fatalf("AppendAuditToolCall 1: %v", err)
	}
	if err := store.AppendAuditToolCall(AuditToolCall{
		TraceID:       "task-1",
		RootTraceID:   "turn-1",
		Runner:        "subtask",
		Step:          0,
		CallIndex:     0,
		ToolName:      "call_extension",
		ResolvedTool:  "mcp_browser_open",
		ToolGroup:     "browser",
		Channel:       "qq:group:100",
		ArgumentsJSON: `{"tool":"mcp_browser_open","arguments":{"url":"https://example.com"}}`,
		OutputText:    "timeout",
		OutputBytes:   7,
		Status:        "error",
		IsError:       true,
		DurationMs:    350,
		StartedAt:     base.Add(2100 * time.Millisecond),
	}); err != nil {
		t.Fatalf("AppendAuditToolCall 2: %v", err)
	}
	if err := store.AppendAuditToolCall(AuditToolCall{
		TraceID:       "turn-old",
		RootTraceID:   "turn-old",
		Runner:        "main",
		ToolName:      "bash",
		ResolvedTool:  "bash",
		ToolGroup:     "core",
		ArgumentsJSON: `{"command":"echo old"}`,
		OutputText:    "old",
		OutputBytes:   3,
		Status:        "ok",
		DurationMs:    10,
		StartedAt:     base.AddDate(0, 0, -100),
	}); err != nil {
		t.Fatalf("AppendAuditToolCall old: %v", err)
	}

	if err := store.AppendAuditEvent(AuditEvent{
		TraceID:     "turn-1",
		RootTraceID: "turn-1",
		Category:    "llm",
		Action:      "chat_call",
		Channel:     "qq:group:100",
		Target:      "response_generate",
		Status:      "ok",
		DurationMs:  500,
		Summary:     "step 0 chat",
		Timestamp:   base.Add(50 * time.Millisecond),
	}); err != nil {
		t.Fatalf("AppendAuditEvent 1: %v", err)
	}
	if err := store.AppendAuditEvent(AuditEvent{
		TraceID:       "task-1",
		ParentTraceID: "turn-1",
		RootTraceID:   "turn-1",
		Category:      "job",
		Action:        "subtask_finish",
		Channel:       "qq:group:100",
		Target:        "task-1",
		Status:        "ok",
		DurationMs:    400,
		Summary:       "subtask done",
		Timestamp:     base.Add(2400 * time.Millisecond),
	}); err != nil {
		t.Fatalf("AppendAuditEvent 2: %v", err)
	}

	// Query by child trace ID must still reconstruct the entire root_trace_id causal chain.
	tr, err := store.GetAuditTrace("task-1")
	if err != nil {
		t.Fatalf("GetAuditTrace: %v", err)
	}
	if tr.RootTraceID != "turn-1" || len(tr.Turns) != 2 || len(tr.ToolCalls) != 2 || len(tr.Events) != 2 {
		t.Fatalf("unexpected trace replay: root=%s turns=%d tools=%d events=%d",
			tr.RootTraceID, len(tr.Turns), len(tr.ToolCalls), len(tr.Events))
	}

	// Filtered queries.
	errTools, err := store.QueryAuditToolCalls(AuditToolCallFilter{Tool: "browser", Status: "error", Limit: 10})
	if err != nil || len(errTools) != 1 || errTools[0].ResolvedTool != "mcp_browser_open" {
		t.Fatalf("QueryAuditToolCalls filtered: %+v err=%v", errTools, err)
	}
	jobEvents, err := store.QueryAuditEvents(AuditEventFilter{Category: "job", Query: "done", Limit: 10})
	if err != nil || len(jobEvents) != 1 || jobEvents[0].Action != "subtask_finish" {
		t.Fatalf("QueryAuditEvents filtered: %+v err=%v", jobEvents, err)
	}

	// Stats window excludes the 100-day-old bash call.
	stats, err := store.AuditStats(base.Add(-time.Hour))
	if err != nil {
		t.Fatalf("AuditStats: %v", err)
	}
	if stats.TurnCount != 2 || stats.ToolCallCount != 2 || stats.ToolErrorCount != 1 || stats.TotalTokens != 1700 || stats.EventCount != 2 {
		t.Fatalf("unexpected AuditStats: %+v", stats)
	}

	// Prune removes only the 100-day-old row.
	removed, err := store.PruneAuditBefore(base.AddDate(0, 0, -30))
	if err != nil || removed != 1 {
		t.Fatalf("PruneAuditBefore: removed=%d err=%v", removed, err)
	}
	remaining, err := store.QueryAuditToolCalls(AuditToolCallFilter{Limit: 10})
	if err != nil || len(remaining) != 2 {
		t.Fatalf("expected 2 remaining tool calls after prune, got %d err=%v", len(remaining), err)
	}
}
