package core

import (
	"context"
	"encoding/json"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Sparrived/albedo/internal/channel"
	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

type hookProvider struct {
	mu       sync.Mutex
	onChat   func(step int, req llm.ChatRequest) (*llm.ChatResult, error)
	requests []llm.ChatRequest
}

func (p *hookProvider) Chat(_ context.Context, req llm.ChatRequest) (*llm.ChatResult, error) {
	p.mu.Lock()
	step := len(p.requests)
	copied := req
	copied.Messages = append([]llm.Message(nil), req.Messages...)
	p.requests = append(p.requests, copied)
	fn := p.onChat
	p.mu.Unlock()
	return fn(step, copied)
}

func (p *hookProvider) GenerateImage(_ context.Context, _ llm.ImageRequest) (*llm.ImageResult, error) {
	return &llm.ImageResult{Bytes: []byte{0x89, 'P', 'N', 'G'}, MimeType: "image/png"}, nil
}

type stubTool struct {
	name   string
	end    bool
	onExec func(tc *TurnContext, args string) ToolResult
}

func (t *stubTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type:     "function",
		Function: llm.ToolFunction{Name: t.name, Description: "stub"},
	}
}

func (t *stubTool) Execute(_ context.Context, tc *TurnContext, args json.RawMessage) ToolResult {
	if t.onExec != nil {
		return t.onExec(tc, string(args))
	}
	return ToolResult{Output: "ok", EndTurn: t.end}
}

type noopChannel struct{}

func (noopChannel) Name() string                                             { return "qq" }
func (noopChannel) Send(_ context.Context, _ channel.OutgoingMessage) (string, error) { return "m1", nil }

func newMidTurnBeing(t *testing.T, prov llm.Provider) *Being {
	t.Helper()
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	cfg.Loop.PrivateDebounceMs = 0
	cfg.Loop.GroupDebounceMs = 0
	cfg.NapCat.MasterID = "10001"
	ws, err := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	if err != nil {
		t.Fatal(err)
	}
	store, err := memory.OpenStore(cfg.DataDir)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })
	b := NewBeing(cfg, prov, ws, store, nil)
	b.RegisterChannel(noopChannel{})
	return b
}

func messageText(m llm.Message) string {
	switch v := m.Content.(type) {
	case string:
		return v
	case []llm.ContentPart:
		var sb strings.Builder
		for _, p := range v {
			if p.Type == "text" {
				sb.WriteString(p.Text)
			}
		}
		return sb.String()
	default:
		return ""
	}
}

func TestMidTurnPrivateChatInjectionAndEndTurnContinue(t *testing.T) {
	var b *Being
	prov := &hookProvider{}
	prov.onChat = func(step int, req llm.ChatRequest) (*llm.ChatResult, error) {
		switch step {
		case 0:
			return &llm.ChatResult{
				ToolCalls: []llm.ToolCall{{ID: "c1", Name: "work", Arguments: "{}"}},
			}, nil
		case 1:
			last := messageText(req.Messages[len(req.Messages)-1])
			if !strings.Contains(last, "[中途新消息") || !strings.Contains(last, "改用 MIT 协议") {
				t.Fatalf("expected mid-turn steering message on step 1, got: %s", last)
			}
			// Simulate calling an EndTurn tool while another follow-up arrives mid-call.
			return &llm.ChatResult{
				ToolCalls: []llm.ToolCall{{ID: "c2", Name: "finish", Arguments: "{}"}},
			}, nil
		case 2:
			last := messageText(req.Messages[len(req.Messages)-1])
			if !strings.Contains(last, "顺便改下 README") {
				t.Fatalf("expected second mid-turn message to keep turn alive past EndTurn, got: %s", last)
			}
			return &llm.ChatResult{Content: "done"}, nil
		default:
			return &llm.ChatResult{Content: "done"}, nil
		}
	}

	b = newMidTurnBeing(t, prov)
	b.Tools.Register(&stubTool{
		name: "work",
		onExec: func(_ *TurnContext, _ string) ToolResult {
			b.Submit(Event{
				ID:        "dm-mid-1",
				Source:    "qq",
				Channel:   "qq:private:10001",
				Actor:     Actor{ID: "10001", Name: "临雀", IsMaster: true},
				Kind:      "message",
				Content:   "等等，改用 MIT 协议就行",
				Timestamp: time.Now().UTC(),
			})
			return ToolResult{Output: "step 1 done"}
		},
	})
	b.Tools.Register(&stubTool{
		name: "finish",
		end:  true,
		onExec: func(_ *TurnContext, _ string) ToolResult {
			b.Submit(Event{
				ID:        "dm-mid-2",
				Source:    "qq",
				Channel:   "qq:private:10001",
				Actor:     Actor{ID: "10001", Name: "临雀", IsMaster: true},
				Kind:      "message",
				Content:   "顺便改下 README",
				Timestamp: time.Now().UTC(),
			})
			return ToolResult{Output: "sent", EndTurn: true}
		},
	})

	b.ProcessBatch(context.Background(), []Event{{
		ID:        "dm-0",
		Source:    "qq",
		Channel:   "qq:private:10001",
		Actor:     Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind:      "message",
		Content:   "帮我加个开源协议",
		Timestamp: time.Now().UTC(),
	}})

	if len(prov.requests) != 3 {
		t.Fatalf("expected 3 LLM steps with mid-turn injections, got %d", len(prov.requests))
	}
	// Verify both mid-turn messages were persisted to history.
	hist, err := b.Store.RecentChannelEvents("qq:private:10001", 10)
	if err != nil {
		t.Fatal(err)
	}
	if len(hist) != 3 {
		t.Fatalf("expected 3 persisted events, got %d", len(hist))
	}
}

func TestMidTurnGroupStashReplayAndMasterIsolation(t *testing.T) {
	var b *Being
	var masterFlags []bool

	prov := &hookProvider{}
	prov.onChat = func(step int, req llm.ChatRequest) (*llm.ChatResult, error) {
		switch step {
		case 0:
			return &llm.ChatResult{
				ToolCalls: []llm.ToolCall{{ID: "g1", Name: "step_bystander", Arguments: "{}"}},
			}, nil
		case 1:
			// Neither casual chatter nor non-master @mention should inject into Master's privileged turn.
			for _, m := range req.Messages {
				txt := messageText(m)
				if strings.Contains(txt, "今天晚饭吃啥") || strings.Contains(txt, "月白2136mb是多少") {
					t.Fatalf("non-master messages must not inject into master-started group turn, got: %s", txt)
				}
			}
			return &llm.ChatResult{
				ToolCalls: []llm.ToolCall{{ID: "g2", Name: "step_master_followup", Arguments: "{}"}},
			}, nil
		case 2:
			// Master's own follow-up MUST flush immediately, WITHOUT pulling in stashed non-master messages.
			last := messageText(req.Messages[len(req.Messages)-1])
			if !strings.Contains(last, "装完顺便打开看看") {
				t.Fatalf("expected master follow-up to inject immediately, got: %s", last)
			}
			if strings.Contains(last, "今天晚饭吃啥") || strings.Contains(last, "月白2136mb是多少") {
				t.Fatalf("non-master stashed messages must stay out of master turn, got: %s", last)
			}
			return &llm.ChatResult{
				ToolCalls: []llm.ToolCall{{ID: "g3", Name: "step_check_perm", Arguments: "{}"}},
			}, nil
		default:
			return &llm.ChatResult{Content: "done"}, nil
		}
	}

	b = newMidTurnBeing(t, prov)
	b.Tools.Register(&stubTool{
		name: "step_bystander",
		onExec: func(tc *TurnContext, _ string) ToolResult {
			masterFlags = append(masterFlags, tc.TriggerIsMaster)
			// Bystander casual chat + non-master @mention + Master addressing someone else -> none should interrupt Master's turn.
			b.Submit(Event{
				ID:        "grp-casual",
				Source:    "qq",
				Channel:   "qq:group:900",
				Actor:     Actor{ID: "20002", Name: "路人甲"},
				Kind:      "message",
				Content:   "今天晚饭吃啥",
				Timestamp: time.Now().UTC(),
			})
			b.Submit(Event{
				ID:              "grp-nonmaster-mention",
				Source:          "qq",
				Channel:         "qq:group:900",
				Actor:           Actor{ID: "30003", Name: "群友乙"},
				Kind:            "message",
				Content:         "月白2136mb是多少",
				AddressedToSelf: true,
				Timestamp:       time.Now().UTC(),
			})
			b.Submit(Event{
				ID:               "grp-master-other",
				Source:           "qq",
				Channel:          "qq:group:900",
				Actor:            Actor{ID: "10001", Name: "临雀", IsMaster: true},
				Kind:             "message",
				Content:          "@路人甲 吃拉面吧",
				AddressedToOther: true,
				Timestamp:        time.Now().UTC(),
			})
			return ToolResult{Output: "ok"}
		},
	})
	b.Tools.Register(&stubTool{
		name: "step_master_followup",
		onExec: func(tc *TurnContext, _ string) ToolResult {
			masterFlags = append(masterFlags, tc.TriggerIsMaster)
			b.Submit(Event{
				ID:        "grp-master-steer",
				Source:    "qq",
				Channel:   "qq:group:900",
				Actor:     Actor{ID: "10001", Name: "临雀", IsMaster: true},
				Kind:      "message",
				Content:   "装完顺便打开看看",
				Timestamp: time.Now().UTC(),
			})
			return ToolResult{Output: "ok"}
		},
	})
	b.Tools.Register(&stubTool{
		name: "step_check_perm",
		onExec: func(tc *TurnContext, _ string) ToolResult {
			masterFlags = append(masterFlags, tc.TriggerIsMaster)
			return ToolResult{Output: "ok", EndTurn: true}
		},
	})

	b.ProcessBatch(context.Background(), []Event{{
		ID:              "grp-0",
		Source:          "qq",
		Channel:         "qq:group:900",
		Actor:           Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind:            "message",
		Content:         "月白去手机装个 B 站",
		AddressedToSelf: true,
		Timestamp:       time.Now().UTC(),
	}})

	if len(masterFlags) != 3 || !masterFlags[0] || !masterFlags[1] || !masterFlags[2] {
		t.Fatalf("expected TriggerIsMaster to remain [true, true, true] throughout master turn, got %v", masterFlags)
	}

	// Non-master messages must replay back into b.batches right after Master's turn exits.
	select {
	case replayed := <-b.batches:
		if len(replayed) != 2 || replayed[0].ID != "grp-casual" || replayed[1].ID != "grp-nonmaster-mention" {
			t.Fatalf("unexpected replayed batch: %+v", replayed)
		}
	default:
		t.Fatalf("expected deferred non-master group messages to replay into b.batches")
	}
}

func TestMidTurnMasterUnaddressedSteeringAndFinalStepReplay(t *testing.T) {
	var b *Being
	prov := &hookProvider{}
	prov.onChat = func(step int, req llm.ChatRequest) (*llm.ChatResult, error) {
		switch step {
		case 0:
			return &llm.ChatResult{
				ToolCalls: []llm.ToolCall{{ID: "m1", Name: "steer", Arguments: "{}"}},
			}, nil
		case 1:
			last := messageText(req.Messages[len(req.Messages)-1])
			if !strings.Contains(last, "停一下，先别推") {
				t.Fatalf("expected master unaddressed follow-up to inject immediately, got: %s", last)
			}
			// Final step (MaxToolSteps=2): message arriving here must NOT be swallowed; it replays.
			return &llm.ChatResult{
				ToolCalls: []llm.ToolCall{{ID: "m2", Name: "final_step", Arguments: "{}"}},
			}, nil
		default:
			return &llm.ChatResult{Content: "done"}, nil
		}
	}

	b = newMidTurnBeing(t, prov)
	b.Config.Guard.MaxToolSteps = 2
	b.Tools.Register(&stubTool{
		name: "steer",
		onExec: func(_ *TurnContext, _ string) ToolResult {
			b.Submit(Event{
				ID:        "grp-master-steer",
				Source:    "qq",
				Channel:   "qq:group:901",
				Actor:     Actor{ID: "10001", Name: "临雀", IsMaster: true},
				Kind:      "message",
				Content:   "停一下，先别推",
				Timestamp: time.Now().UTC(),
			})
			return ToolResult{Output: "ok"}
		},
	})
	b.Tools.Register(&stubTool{
		name: "final_step",
		onExec: func(_ *TurnContext, _ string) ToolResult {
			b.Submit(Event{
				ID:        "grp-last-step-msg",
				Source:    "qq",
				Channel:   "qq:group:901",
				Actor:     Actor{ID: "10001", Name: "临雀", IsMaster: true},
				Kind:      "message",
				Content:   "算了还是推吧",
				Timestamp: time.Now().UTC(),
			})
			return ToolResult{Output: "ok"}
		},
	})

	b.ProcessBatch(context.Background(), []Event{{
		ID:              "grp-init",
		Source:          "qq",
		Channel:         "qq:group:901",
		Actor:           Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind:            "message",
		Content:         "月白加个 LICENSE",
		AddressedToSelf: true,
		Timestamp:       time.Now().UTC(),
	}})

	select {
	case replayed := <-b.batches:
		if len(replayed) != 1 || replayed[0].ID != "grp-last-step-msg" {
			t.Fatalf("unexpected final-step replayed batch: %+v", replayed)
		}
	default:
		t.Fatalf("expected message arriving on final step to replay into b.batches")
	}
}
