package core_test

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"sync"
	"testing"
	"time"
	"unicode/utf8"

	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

type jobDeliveryProvider struct {
	mu          sync.Mutex
	chatHandler func(callIdx int, req llm.ChatRequest) (*llm.ChatResult, error)
	imgHandler  func(req llm.ImageRequest) (*llm.ImageResult, error)
	chatCalls   int
	lastPrompts []string
}

func (p *jobDeliveryProvider) Chat(_ context.Context, req llm.ChatRequest) (*llm.ChatResult, error) {
	p.mu.Lock()
	idx := p.chatCalls
	p.chatCalls++
	if len(req.Messages) > 0 {
		if s, ok := req.Messages[len(req.Messages)-1].Content.(string); ok {
			p.lastPrompts = append(p.lastPrompts, s)
		}
	}
	h := p.chatHandler
	p.mu.Unlock()
	if h != nil {
		return h(idx, req)
	}
	return &llm.ChatResult{Content: "done"}, nil
}

func (p *jobDeliveryProvider) GenerateImage(_ context.Context, req llm.ImageRequest) (*llm.ImageResult, error) {
	p.mu.Lock()
	h := p.imgHandler
	p.mu.Unlock()
	if h != nil {
		return h(req)
	}
	return &llm.ImageResult{Bytes: []byte{0x89, 'P', 'N', 'G'}, MimeType: "image/png"}, nil
}

func TestJobDoneDirectReplyBypassesProactiveCooldownAndQuota(t *testing.T) {
	prov := &jobDeliveryProvider{
		chatHandler: func(_ int, req llm.ChatRequest) (*llm.ChatResult, error) {
			// Background worker calls have PromptCacheKey "bg:..."
			if strings.HasPrefix(req.PromptCacheKey, "bg:") {
				return &llm.ChatResult{Content: "后台任务已完成：查到最新折扣结果"}, nil
			}
			// Main loop job_done turn calls send_message back to group
			args, _ := json.Marshal(map[string]any{
				"channel": "qq:group:999",
				"text":    "查完啦，这是结果喵",
			})
			return &llm.ChatResult{
				ToolCalls: []llm.ToolCall{{ID: "send-1", Name: "send_message", Arguments: string(args)}},
			}, nil
		},
	}
	being, ch := newTestBeing(t, prov)
	being.Config.Guard.GroupProactivePerHour = 1
	being.Config.Guard.GroupProactiveMinGapSeconds = 300

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go func() { _ = being.Run(ctx) }()

	// Run 3 back-to-back direct-triggered background tasks on the SAME group within milliseconds.
	// Previously, task #1 consumed the proactive cooldown/quota and tasks #2 and #3 were blocked by Guard!
	for i := 1; i <= 3; i++ {
		if !being.AcquireBackgroundSlot() {
			t.Fatalf("expected free background slot for task %d", i)
		}
		being.RunBackgroundTask(core.BackgroundTaskRequest{
			TaskID:        "task-direct-" + string(rune('0'+i)),
			Goal:          "查询资料",
			TargetChannel: "qq:group:999",
			TriggerActor:  "无妄",
			TriggerActors: []string{"20001"},
			DirectTrigger: true,
			MaxSteps:      3,
		})
	}

	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		ch.mu.Lock()
		n := len(ch.sent)
		ch.mu.Unlock()
		if n >= 3 {
			break
		}
		time.Sleep(20 * time.Millisecond)
	}

	ch.mu.Lock()
	sentCount := len(ch.sent)
	ch.mu.Unlock()
	if sentCount != 3 {
		t.Fatalf("expected all 3 direct-triggered job_done results delivered to group, got %d", sentCount)
	}

	// Direct job_done deliveries must NOT consume proactive group quota/cooldown.
	if ok, reason := being.Guard.AllowSend("qq:group:999", false, time.Now().UTC()); !ok {
		t.Fatalf("expected proactive group quota to remain untouched after direct job_done deliveries, got denied: %s", reason)
	}
}

func TestJobDoneNonDirectStillRespectsProactiveGuard(t *testing.T) {
	prov := &jobDeliveryProvider{
		chatHandler: func(_ int, req llm.ChatRequest) (*llm.ChatResult, error) {
			// Only send once per turn (if tool returned error on step 1, stop)
			if len(req.Messages) > 0 && req.Messages[len(req.Messages)-1].Role == "tool" {
				return &llm.ChatResult{Content: "群聊冷却中，先不发"}, nil
			}
			args, _ := json.Marshal(map[string]any{
				"channel": "qq:group:999",
				"text":    "顺手分享一下后台发现",
			})
			return &llm.ChatResult{
				ToolCalls: []llm.ToolCall{{ID: "send-1", Name: "send_message", Arguments: string(args)}},
			}, nil
		},
	}
	being, ch := newTestBeing(t, prov)

	for _, id := range []string{"jobdone:bg-1", "jobdone:bg-2"} {
		being.ProcessBatch(context.Background(), []core.Event{{
			ID:          id,
			Source:      "job",
			Channel:     "qq:group:999",
			Actor:       core.Actor{ID: "system", Name: "spawn_task"},
			Kind:        "job_done",
			Content:     "非直接触发的后台任务完成",
			DirectReply: false,
			Timestamp:   time.Now().UTC(),
		}})
	}

	ch.mu.Lock()
	sentCount := len(ch.sent)
	ch.mu.Unlock()
	if sentCount != 1 {
		t.Fatalf("expected non-direct job_done to stay rate-limited to 1 proactive send, got %d", sentCount)
	}
}

func TestJobDoneHushPhraseDoesNotMuteGroup(t *testing.T) {
	prov := &jobDeliveryProvider{}
	being, _ := newTestBeing(t, prov)

	being.Submit(core.Event{
		ID:              "jobdone:hush-text-1",
		Source:          "job",
		Channel:         "qq:group:999",
		Actor:           core.Actor{ID: "system", Name: "spawn_task"},
		Kind:            "job_done",
		Content:         "文章摘录：评论区有人喊「闭嘴」「安静一下」",
		AddressedToSelf: true,
		DirectReply:     true,
		Timestamp:       time.Now().UTC(),
	})

	if ok, reason := being.Guard.AllowSend("qq:group:999", false, time.Now().UTC()); !ok {
		t.Fatalf("non-message job_done containing hush words must NOT mute group, got: %s", reason)
	}
}

func TestJobDoneRetriesBoundedlyOnLLMFailureAndPreservesDirectReply(t *testing.T) {
	var failCalls bool = true
	var mu sync.Mutex
	prov := &jobDeliveryProvider{
		chatHandler: func(_ int, req llm.ChatRequest) (*llm.ChatResult, error) {
			mu.Lock()
			shouldFail := failCalls
			mu.Unlock()
			if shouldFail {
				return nil, &llm.Error{Code: "STREAM_ERROR", Message: "上游流式响应失败", Retryable: true}
			}
			args, _ := json.Marshal(map[string]any{
				"channel": "qq:group:999",
				"text":    "补发成功啦喵",
			})
			return &llm.ChatResult{
				ToolCalls: []llm.ToolCall{{ID: "send-retry", Name: "send_message", Arguments: string(args)}},
			}, nil
		},
	}
	being, ch := newTestBeing(t, prov)

	// 1. Direct job_done hits STREAM_ERROR -> schedules jobretry:direct:1:<base> (~15s delay)
	before := time.Now().UTC()
	being.ProcessBatch(context.Background(), []core.Event{{
		ID:          "jobdone:task-retry-1",
		Source:      "job",
		Channel:     "qq:group:999",
		Actor:       core.Actor{ID: "system", Name: "spawn_task"},
		Kind:        "job_done",
		Content:     "task_id=task-retry-1 成果汇总",
		DirectReply: true,
		Timestamp:   before,
	}})

	pending, err := being.Store.ListPendingWakes()
	if err != nil || len(pending) != 1 || pending[0].ID != "jobretry:direct:1:task-retry-1" {
		t.Fatalf("expected jobretry:direct:1:task-retry-1 scheduled, got %+v err=%v", pending, err)
	}
	if d := pending[0].DueAt.Sub(before); d < 10*time.Second || d > 25*time.Second {
		t.Fatalf("expected ~15s backoff for attempt 1 STREAM_ERROR, got %v", d)
	}

	// 2. Internal jobretry wakes must NOT leak into [待唤醒备忘] on unrelated user turns
	mu.Lock()
	failCalls = false
	mu.Unlock()
	being.ProcessBatch(context.Background(), []core.Event{{
		ID:              "msg-check-prompt",
		Source:          "qq",
		Channel:         "qq:group:888",
		Actor:           core.Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind:            "message",
		Content:         "月白在吗",
		AddressedToSelf: true,
		Timestamp:       time.Now().UTC(),
	}})
	prov.mu.Lock()
	lastPrompt := prov.lastPrompts[len(prov.lastPrompts)-1]
	prov.mu.Unlock()
	if strings.Contains(lastPrompt, "jobretry:") {
		t.Fatalf("internal jobretry wake must not appear in [待唤醒备忘], got:\n%s", lastPrompt)
	}

	// 3. Exhaust proactive group quota on qq:group:999, then make the retry wake due immediately
	// and run the loop: it must fire as job_done with DirectReply=true and bypass proactive cooldown!
	being.Guard.RecordProactiveGroupSend("qq:group:999", time.Now().UTC())
	if ok, _ := being.Guard.AllowSend("qq:group:999", false, time.Now().UTC()); ok {
		t.Fatal("expected proactive send to be blocked after recording proactive send")
	}
	_, _ = being.Store.CancelWake("jobretry:direct:1:task-retry-1")
	if err := being.Store.ScheduleWake(memory.Wake{
		ID:        "jobretry:direct:1:task-retry-immediate",
		DueAt:     time.Now().UTC().Add(-time.Second),
		Channel:   "qq:group:999",
		Note:      "task_id=task-retry-immediate 成果汇总",
		CreatedAt: time.Now().UTC(),
	}); err != nil {
		t.Fatalf("ScheduleWake failed: %v", err)
	}

	ch.mu.Lock()
	ch.sent = nil
	ch.mu.Unlock()

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go func() { _ = being.Run(ctx) }()

	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		ch.mu.Lock()
		n := len(ch.sent)
		ch.mu.Unlock()
		if n >= 1 {
			break
		}
		time.Sleep(20 * time.Millisecond)
	}
	cancel()

	ch.mu.Lock()
	if len(ch.sent) != 1 || ch.sent[0].Text != "补发成功啦喵" {
		ch.mu.Unlock()
		t.Fatalf("expected retried direct job_done to deliver despite proactive cooldown, got %+v", ch.sent)
	}
	ch.mu.Unlock()

	// 4. Attempt 3 failure reaches cap -> must NOT schedule attempt 4
	mu.Lock()
	failCalls = true
	mu.Unlock()
	being.ProcessBatch(context.Background(), []core.Event{{
		ID:          "jobretry:direct:3:task-retry-cap",
		Source:      "job",
		Channel:     "qq:group:999",
		Actor:       core.Actor{ID: "system", Name: "spawn_task"},
		Kind:        "job_done",
		Content:     "task_id=task-retry-cap",
		DirectReply: true,
		Timestamp:   time.Now().UTC(),
	}})
	pending2, _ := being.Store.ListPendingWakes()
	if len(pending2) != 0 {
		t.Fatalf("expected no retry scheduled after attempt 3, got %+v", pending2)
	}

	// 5. Non-retryable HTTP 400 error must NOT schedule retry
	prov400 := &failingWakeProvider{err: &llm.Error{Code: "UPSTREAM_ERROR", StatusCode: 400, Message: "bad_request", Retryable: false}}
	being400, _ := newTestBeing(t, prov400)
	being400.ProcessBatch(context.Background(), []core.Event{{
		ID:          "jobdone:task-400",
		Source:      "job",
		Channel:     "qq:group:999",
		Actor:       core.Actor{ID: "system", Name: "spawn_task"},
		Kind:        "job_done",
		Content:     "task_id=task-400",
		DirectReply: true,
		Timestamp:   time.Now().UTC(),
	}})
	pending400, _ := being400.Store.ListPendingWakes()
	if len(pending400) != 0 {
		t.Fatalf("expected no retry on non-retryable HTTP 400, got %+v", pending400)
	}
}

func TestAsyncGenerateImageJobDoneAndRetryDeliverThroughProactiveCooldown(t *testing.T) {
	var imgAttempts int
	var mu sync.Mutex
	prov := &jobDeliveryProvider{
		chatHandler: func(_ int, req llm.ChatRequest) (*llm.ChatResult, error) {
			if len(req.Messages) > 0 && req.Messages[len(req.Messages)-1].Role == "tool" {
				return &llm.ChatResult{Content: "处理完毕"}, nil
			}
			var lastText string
			if len(req.Messages) > 0 {
				if s, ok := req.Messages[len(req.Messages)-1].Content.(string); ok {
					lastText = s
				}
			}
			switch {
			case strings.Contains(lastText, "后台画好图啦"):
				sendArgs, _ := json.Marshal(map[string]any{"channel": "qq:group:999", "text": "这次画好啦喵！"})
				return &llm.ChatResult{
					ToolCalls: []llm.ToolCall{{ID: "s2", Name: "send_message", Arguments: string(sendArgs)}},
				}, nil
			case strings.Contains(lastText, "后台生图失败"):
				// First job_done (failure): tell user + retry generate_image
				sendArgs, _ := json.Marshal(map[string]any{"channel": "qq:group:999", "text": "刚才有张图没读进去，我换个格式再画一次喵", "continue_turn": true})
				return &llm.ChatResult{
					ToolCalls: []llm.ToolCall{
						{ID: "s1", Name: "send_message", Arguments: string(sendArgs)},
						{ID: "img-2", Name: "generate_image", Arguments: `{"prompt":"五只bot送蛋糕 v2","async":true}`},
					},
				}, nil
			default:
				// Initial user turn: kick off async generate_image without caption (reports back via job_done)
				return &llm.ChatResult{
					ToolCalls: []llm.ToolCall{{
						ID:        "img-1",
						Name:      "generate_image",
						Arguments: `{"prompt":"五只bot送蛋糕","async":true}`,
					}},
				}, nil
			}
		},
		imgHandler: func(_ llm.ImageRequest) (*llm.ImageResult, error) {
			mu.Lock()
			imgAttempts++
			n := imgAttempts
			mu.Unlock()
			if n == 1 {
				return nil, errors.New("Invalid image data")
			}
			return &llm.ImageResult{Bytes: []byte{0x89, 'P', 'N', 'G', 0x0d, 0x0a}, MimeType: "image/png"}, nil
		},
	}

	being, ch := newTestBeing(t, prov)
	being.Config.Loop.GroupDebounceMs = 0
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go func() { _ = being.Run(ctx) }()

	// Reproduces the exact 2026-12-18 14:20 & 15:41 incident:
	// User requests image -> attempt #1 fails (job_done) -> Yuebai apologizes & retries -> attempt #2 succeeds 1s later (job_done).
	// Both messages MUST deliver without hitting the 5-minute proactive cooldown!
	being.Submit(core.Event{
		ID:              "img-req-1",
		Source:          "qq",
		Channel:         "qq:group:999",
		Actor:           core.Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind:            "message",
		Content:         "月白画五只bot送蛋糕",
		AddressedToSelf: true,
		Timestamp:       time.Now().UTC(),
	})

	deadline := time.Now().Add(4 * time.Second)
	for time.Now().Before(deadline) {
		ch.mu.Lock()
		n := len(ch.sent)
		ch.mu.Unlock()
		if n >= 2 {
			break
		}
		time.Sleep(25 * time.Millisecond)
	}

	ch.mu.Lock()
	defer ch.mu.Unlock()
	if len(ch.sent) != 2 {
		t.Fatalf("expected both failure notice and retried image job_done to deliver, got %d: %+v", len(ch.sent), ch.sent)
	}
}

func TestBackgroundExecJobDonePreservesDirectReply(t *testing.T) {
	prov := &jobDeliveryProvider{
		chatHandler: func(_ int, req llm.ChatRequest) (*llm.ChatResult, error) {
			if len(req.Messages) > 0 && req.Messages[len(req.Messages)-1].Role == "tool" {
				return &llm.ChatResult{Content: "已提交"}, nil
			}
			var lastText string
			if len(req.Messages) > 0 {
				if s, ok := req.Messages[len(req.Messages)-1].Content.(string); ok {
					lastText = s
				}
			}
			if strings.Contains(lastText, "后台命令已完成") {
				sendArgs, _ := json.Marshal(map[string]any{"channel": "qq:group:999", "text": "后台脚本跑完啦喵"})
				return &llm.ChatResult{
					ToolCalls: []llm.ToolCall{{ID: "s-bg", Name: "send_message", Arguments: string(sendArgs)}},
				}, nil
			}
			return &llm.ChatResult{
				ToolCalls: []llm.ToolCall{{
					ID:        "bg-exec-1",
					Name:      "call_extension",
					Arguments: `{"tool":"background_exec","arguments":{"command":"echo ok_job"}}`,
				}},
			}, nil
		},
	}

	being, ch := newTestBeing(t, prov)
	being.Config.Loop.GroupDebounceMs = 0
	// Exhaust proactive group quota before background_exec runs.
	being.Guard.RecordProactiveGroupSend("qq:group:999", time.Now().UTC())

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go func() { _ = being.Run(ctx) }()

	being.Submit(core.Event{
		ID:              "bg-exec-req",
		Source:          "qq",
		Channel:         "qq:group:999",
		Actor:           core.Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind:            "message",
		Content:         "月白跑个后台命令",
		AddressedToSelf: true,
		Timestamp:       time.Now().UTC(),
	})

	deadline := time.Now().Add(4 * time.Second)
	for time.Now().Before(deadline) {
		ch.mu.Lock()
		n := len(ch.sent)
		ch.mu.Unlock()
		if n >= 1 {
			break
		}
		time.Sleep(25 * time.Millisecond)
	}

	ch.mu.Lock()
	defer ch.mu.Unlock()
	if len(ch.sent) != 1 || ch.sent[0].Text != "后台脚本跑完啦喵" {
		t.Fatalf("expected direct-triggered background_exec job_done to bypass proactive cooldown, got %+v", ch.sent)
	}
}

func TestTruncateUTF8HeadAndTailPreserveValidUTF8(t *testing.T) {
	cn := strings.Repeat("月白长程任务结果测试", 10) // 300 bytes (each Chinese rune = 3 bytes)
	for maxBytes := 1; maxBytes <= 40; maxBytes++ {
		head, truncH := core.TruncateUTF8Head(cn, maxBytes)
		if !truncH || len(head) > maxBytes || !utf8.ValidString(head) {
			t.Fatalf("TruncateUTF8Head(maxBytes=%d) invalid: trunc=%v len=%d valid=%v", maxBytes, truncH, len(head), utf8.ValidString(head))
		}
		tail, truncT := core.TruncateUTF8Tail(cn, maxBytes)
		if !truncT || len(tail) > maxBytes || !utf8.ValidString(tail) {
			t.Fatalf("TruncateUTF8Tail(maxBytes=%d) invalid: trunc=%v len=%d valid=%v", maxBytes, truncT, len(tail), utf8.ValidString(tail))
		}
	}

	// Already invalid UTF-8 shorter than maxBytes must still be sanitized
	corrupt := "前缀\xff\xfe后缀"
	cleanH, truncH := core.TruncateUTF8Head(corrupt, 100)
	if truncH || !utf8.ValidString(cleanH) || cleanH != "前缀后缀" {
		t.Fatalf("expected sanitized valid UTF-8, got %q trunc=%v valid=%v", cleanH, truncH, utf8.ValidString(cleanH))
	}
	cleanT, truncT := core.TruncateUTF8Tail(corrupt, 100)
	if truncT || !utf8.ValidString(cleanT) || cleanT != "前缀后缀" {
		t.Fatalf("expected sanitized valid UTF-8 tail, got %q trunc=%v valid=%v", cleanT, truncT, utf8.ValidString(cleanT))
	}
}
