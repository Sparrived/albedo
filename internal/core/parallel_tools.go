package core

import (
	"context"
	"encoding/json"
	"strings"
	"sync"
	"time"

	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

// isConcurrentSafeTool reports whether a tool call is strictly read-only / stateless
// and safe to run concurrently alongside other read-only calls emitted in the same LLM step.
func isConcurrentSafeTool(name string) bool {
	switch name {
	case "load_tools", "web_search", "web_fetch", "search_history",
		"read_image", "read_document", "file_read", "file_list",
		"memory_read", "browse_world_feed":
		return true
	}
	return strings.HasPrefix(name, "mcp_arxiv_research_")
}

func isConcurrentSafeCall(call llm.ToolCall) bool {
	if call.Name == "call_extension" {
		var args struct {
			Tool string `json:"tool"`
		}
		if err := json.Unmarshal([]byte(call.Arguments), &args); err == nil && strings.TrimSpace(args.Tool) != "" {
			return isConcurrentSafeTool(strings.TrimSpace(args.Tool))
		}
		return false
	}
	return isConcurrentSafeTool(call.Name)
}

// executeToolBatch executes a single LLM step's tool calls while preserving exact result order.
// Contiguous runs of concurrent-safe read-only calls execute in parallel via WaitGroup,
// whereas stateful/side-effect calls (send_message, bash, browser, phone, writes) execute serially.
func (b *Being) executeToolBatch(
	ctx context.Context,
	tc *TurnContext,
	calls []llm.ToolCall,
	excluded map[string]bool,
) ([]ToolResult, time.Duration) {
	started := time.Now()
	results := make([]ToolResult, len(calls))
	if len(calls) == 0 {
		return results, 0
	}

	type callAuditMeta struct {
		startedAt  time.Time
		durationMs int64
		status     string
		concurrent bool
	}
	audits := make([]callAuditMeta, len(calls))

	runOne := func(idx int, call llm.ToolCall, concurrent bool) ToolResult {
		t0 := time.Now()
		var res ToolResult
		status := "ok"
		if tc != nil && len(tc.priorCalls) > 0 && tc.priorCalls[handoffCallKey(call.Name, call.Arguments)] {
			res = ToolResult{Output: "这个调用在前台已尝试过，请用已有记录，不要重做。", IsError: true}
			status = "blocked"
		} else if excluded != nil && excluded[call.Name] {
			res = ToolResult{
				Output: "后台分身不能直接调用该工具，请把结果写进最终摘要交回主意识处理。",
			}
			status = "blocked"
		} else {
			res = b.Tools.Execute(ctx, tc, call.Name, call.Arguments)
			if res.IsError {
				status = "error"
			}
		}
		audits[idx] = callAuditMeta{
			startedAt:  t0.UTC(),
			durationMs: time.Since(t0).Milliseconds(),
			status:     status,
			concurrent: concurrent,
		}
		return res
	}

	for i := 0; i < len(calls); {
		if !isConcurrentSafeCall(calls[i]) {
			results[i] = runOne(i, calls[i], false)
			i++
			continue
		}
		j := i + 1
		for j < len(calls) && isConcurrentSafeCall(calls[j]) {
			j++
		}
		if j-i == 1 {
			results[i] = runOne(i, calls[i], false)
		} else {
			var wg sync.WaitGroup
			for k := i; k < j; k++ {
				idx := k
				call := calls[idx]
				wg.Add(1)
				go func() {
					defer wg.Done()
					results[idx] = runOne(idx, call, true)
				}()
			}
			wg.Wait()
		}
		i = j
	}

	if b.AuditEnabled() {
		traceID := ""
		rootTraceID := ""
		runner := "main"
		step := 0
		channel := ""
		actorID := ""
		actorName := ""
		isMaster := false
		if tc != nil {
			traceID = tc.TraceID
			rootTraceID = tc.RootTraceID
			if tc.Runner != "" {
				runner = tc.Runner
			}
			step = tc.Step
			channel = tc.TriggerChannel
			actorID = tc.TriggerActorID
			actorName = tc.TriggerActor
			isMaster = tc.TriggerIsMaster
		}
		if traceID == "" {
			traceID = b.NewTraceID("toolbatch")
		}
		if rootTraceID == "" {
			rootTraceID = traceID
		}
		for i, call := range calls {
			res := results[i]
			meta := audits[i]
			resolvedTool, _ := actualHandoffCall(call.Name, call.Arguments)
			if strings.TrimSpace(resolvedTool) == "" {
				resolvedTool = call.Name
			}
			var media []map[string]string
			for _, p := range res.ImagePaths {
				media = append(media, map[string]string{"kind": "image", "path": p})
			}
			for _, p := range res.AudioPaths {
				media = append(media, map[string]string{"kind": "audio", "path": p})
			}
			mediaJSON := "[]"
			if len(media) > 0 {
				mediaJSON = memory.EncodeAuditJSON(media, 4096, "[]")
			}
			b.RecordAuditToolCall(memory.AuditToolCall{
				TraceID:       traceID,
				RootTraceID:   rootTraceID,
				Runner:        runner,
				Step:          step,
				CallIndex:     i,
				ToolCallID:    call.ID,
				ToolName:      call.Name,
				ResolvedTool:  resolvedTool,
				ToolGroup:     b.Tools.GroupOf(resolvedTool),
				Channel:       channel,
				ActorID:       actorID,
				ActorName:     actorName,
				IsMaster:      isMaster,
				ArgumentsJSON: call.Arguments,
				OutputText:    res.Output,
				OutputBytes:   len(res.Output),
				MediaJSON:     mediaJSON,
				Status:        meta.status,
				IsError:       res.IsError,
				EndTurn:       res.EndTurn,
				Concurrent:    meta.concurrent,
				DurationMs:    meta.durationMs,
				StartedAt:     meta.startedAt,
			})
		}
	}

	return results, time.Since(started)
}
