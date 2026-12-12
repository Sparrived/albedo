package core_test

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
)

type handoffFixture struct {
	fg, bg  atomic.Int32
	mode    string
	req     chan llm.ChatRequest
	release chan struct{}
}

func (p *handoffFixture) Chat(ctx context.Context, req llm.ChatRequest) (*llm.ChatResult, error) {
	if req.Model == "fixture-worker" {
		if p.bg.Add(1) == 1 {
			p.req <- req
			select {
			case <-p.release:
			case <-ctx.Done():
				return nil, ctx.Err()
			}
			return &llm.ChatResult{ToolCalls: []llm.ToolCall{{ID: "fixture-duplicate", Name: "probe_handoff", Arguments: `{ "part" : 1 }`}}}, nil
		}
		return &llm.ChatResult{Content: "worker-final-fixture"}, nil
	}
	n := p.fg.Add(1)
	if n == 2 {
		if p.mode == "retry" {
			return nil, &llm.Error{Code: "STREAM_ERROR", Retryable: true, Message: "fixture transient stream"}
		}
		if p.mode == "permanent" {
			return nil, &llm.Error{Code: "UPSTREAM_ERROR", StatusCode: 403, Message: "fixture denied"}
		}
	}
	calls := []llm.ToolCall{{ID: fmt.Sprintf("fixture-%d", n), Name: "probe_handoff", Arguments: `{"part":1}`}}
	if p.mode == "already_dispatched" {
		calls = append(calls, llm.ToolCall{ID: "fixture-existing-job", Name: "generate_image", Arguments: `{}`})
	}
	return &llm.ChatResult{ToolCalls: calls}, nil
}
func (*handoffFixture) GenerateImage(context.Context, llm.ImageRequest) (*llm.ImageResult, error) {
	return nil, fmt.Errorf("unexpected")
}

type handoffProbe struct{ calls atomic.Int32 }

type handoffImageFixture struct{}

func (handoffImageFixture) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{Type: "function", Function: llm.ToolFunction{Name: "generate_image"}}
}
func (handoffImageFixture) Execute(context.Context, *core.TurnContext, json.RawMessage) core.ToolResult {
	return core.ToolResult{Output: "already running imgjob-fixture"}
}

func (*handoffProbe) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{Type: "function", Function: llm.ToolFunction{Name: "probe_handoff"}}
}
func (p *handoffProbe) Execute(context.Context, *core.TurnContext, json.RawMessage) core.ToolResult {
	p.calls.Add(1)
	return core.ToolResult{Output: "completed-tool-fixture"}
}

func TestAutomaticHandoffKeepsCompletedToolResults(t *testing.T) {
	for _, mode := range []string{"budget", "retry", "permanent", "pool_full", "already_dispatched"} {
		t.Run(mode, func(t *testing.T) {
			p := &handoffFixture{mode: mode, req: make(chan llm.ChatRequest, 1), release: make(chan struct{})}
			defer close(p.release)
			b, ch := newTestBeing(t, p)
			b.Config.Guard.MaxToolSteps = 1
			if mode == "retry" || mode == "permanent" {
				b.Config.Guard.MaxToolSteps = 3
			}
			if mode == "pool_full" {
				for b.AcquireBackgroundSlot() {
					defer b.ReleaseBackgroundSlot()
				}
			}
			b.Config.LLM.ChatTask = "fixture-chat"
			b.Config.LLM.WorkerTask = "fixture-worker"
			probe := &handoffProbe{}
			b.Tools.Register(probe)
			if mode == "already_dispatched" {
				b.Tools.Register(handoffImageFixture{})
			}
			b.ProcessBatch(context.Background(), []core.Event{{ID: "auto-test-" + mode, Source: "qq", Channel: "qq:private:9002", Kind: "message", Content: "原请求 fixture-task", AddressedToSelf: true, Actor: core.Actor{ID: "9002", Name: "Fixture"}, Timestamp: time.Now()}})
			if mode == "permanent" || mode == "pool_full" || mode == "already_dispatched" {
				if len(b.ActiveBackgroundJobs("qq:private:9002")) != 0 || p.bg.Load() != 0 {
					t.Fatal("ineligible turn must not start a worker")
				}
				if mode == "pool_full" && (len(ch.sent) != 1 || !strings.Contains(ch.sent[0].Text, "后台暂时满了")) {
					t.Fatal("missing single capacity receipt")
				}
				return
			}
			select {
			case req := <-p.req:
				if probe.calls.Load() != 1 || p.bg.Load() != 1 {
					t.Fatal("foreground tool was replayed or worker duplicated")
				}
				var found bool
				for _, m := range req.Messages {
					if m.Role == "tool" && m.ToolCallID == "fixture-1" && strings.Contains(fmt.Sprint(m.Content), "completed-tool-fixture") {
						found = true
					}
				}
				if !found {
					t.Fatal("worker did not inherit completed result in the original tool transcript")
				}
				for _, tool := range req.Tools {
					switch tool.Function.Name {
					case "spawn_task", "send_message":
						t.Fatalf("worker exposed %s", tool.Function.Name)
					}
				}
				if len(b.ActiveBackgroundJobs("qq:private:9002")) != 1 {
					t.Fatal("missing active job")
				}
			case <-time.After(800 * time.Millisecond):
				t.Fatal("foreground silently ended without a background continuation")
			}
			// Release worker before the fixture's SQLite cleanup.
			p.release <- struct{}{}
			until := time.Now().Add(time.Second)
			for len(b.ActiveBackgroundJobs("qq:private:9002")) != 0 && time.Now().Before(until) {
				time.Sleep(time.Millisecond)
			}
			if len(b.ActiveBackgroundJobs("qq:private:9002")) != 0 {
				t.Fatal("worker did not finish")
			}
			if p.bg.Load() != 2 || probe.calls.Load() != 1 {
				t.Fatal("worker repeated a foreground operation")
			}
			var count int
			if err := b.Store.DB().QueryRow("SELECT count(*) FROM jobs WHERE channel=? AND status=? AND output=?", "qq:private:9002", "done", "worker-final-fixture").Scan(&count); err != nil || count != 1 {
				t.Fatalf("missing completed worker job: count=%d err=%v", count, err)
			}
		})
	}
}
