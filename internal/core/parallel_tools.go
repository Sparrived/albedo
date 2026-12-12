package core

import (
	"context"
	"encoding/json"
	"strings"
	"sync"
	"time"

	"github.com/Sparrived/albedo/internal/llm"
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

	runOne := func(call llm.ToolCall) ToolResult {
		if len(tc.priorCalls) > 0 && tc.priorCalls[handoffCallKey(call.Name, call.Arguments)] {
			return ToolResult{Output: "这个调用在前台已尝试过，请用已有记录，不要重做。", IsError: true}
		}
		if excluded != nil && excluded[call.Name] {
			return ToolResult{
				Output: "后台分身不能直接调用该工具，请把结果写进最终摘要交回主意识处理。",
			}
		}
		return b.Tools.Execute(ctx, tc, call.Name, call.Arguments)
	}

	for i := 0; i < len(calls); {
		if !isConcurrentSafeCall(calls[i]) {
			results[i] = runOne(calls[i])
			i++
			continue
		}
		j := i + 1
		for j < len(calls) && isConcurrentSafeCall(calls[j]) {
			j++
		}
		if j-i == 1 {
			results[i] = runOne(calls[i])
		} else {
			var wg sync.WaitGroup
			for k := i; k < j; k++ {
				idx := k
				call := calls[idx]
				wg.Add(1)
				go func() {
					defer wg.Done()
					results[idx] = runOne(call)
				}()
			}
			wg.Wait()
		}
		i = j
	}
	return results, time.Since(started)
}
