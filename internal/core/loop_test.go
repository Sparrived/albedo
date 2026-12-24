package core_test

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Sparrived/albedo/internal/channel"
	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
	"github.com/Sparrived/albedo/internal/tools"
)

type scriptProvider struct {
	mu      sync.Mutex
	replies []*llm.ChatResult
	calls   int
}

func (p *scriptProvider) Chat(_ context.Context, _ llm.ChatRequest) (*llm.ChatResult, error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.calls >= len(p.replies) {
		return &llm.ChatResult{Content: "done"}, nil
	}
	r := p.replies[p.calls]
	p.calls++
	return r, nil
}

func (p *scriptProvider) GenerateImage(_ context.Context, _ llm.ImageRequest) (*llm.ImageResult, error) {
	return &llm.ImageResult{Bytes: []byte{0x89, 'P', 'N', 'G'}, MimeType: "image/png"}, nil
}

type mockChannel struct {
	mu   sync.Mutex
	sent []channel.OutgoingMessage
}

func (m *mockChannel) Name() string { return "qq" }
func (m *mockChannel) Send(_ context.Context, msg channel.OutgoingMessage) (string, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.sent = append(m.sent, msg)
	return "mid-1", nil
}

func newTestBeing(t *testing.T, prov llm.Provider) (*core.Being, *mockChannel) {
	t.Helper()
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	cfg.NapCat.MasterID = "10001"
	cfg.Guard.GroupProactivePerHour = 1

	ws, err := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	if err != nil {
		t.Fatal(err)
	}
	store, err := memory.OpenStore(cfg.DataDir)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = store.Close() })

	being := core.NewBeing(cfg, prov, ws, store, nil)
	tools.RegisterBuiltin(being)
	ch := &mockChannel{}
	being.RegisterChannel(ch)
	return being, ch
}

func TestSelfWakeCanCreateFileAndSendToMasterInSameTurn(t *testing.T) {
	// Proves the "tool-person paradox" is gone: during a self-initiated wake turn,
	// she can write a real file in $HOME and immediately send it + text to master.
	argsWrite, _ := json.Marshal(map[string]any{"path": "chart.txt", "content": "real artifact"})
	argsSend, _ := json.Marshal(map[string]any{
		"channel": "qq:private:10001",
		"text":    "刚跑出来的脚本结果，给你看看",
		"files":   []string{"~/chart.txt"},
	})
	prov := &scriptProvider{replies: []*llm.ChatResult{
		{ToolCalls: []llm.ToolCall{{ID: "c1", Name: "file_write", Arguments: string(argsWrite)}}},
		{ToolCalls: []llm.ToolCall{{ID: "c2", Name: "send_message", Arguments: string(argsSend)}}},
		{Content: "发给临雀了"},
	}}
	being, ch := newTestBeing(t, prov)

	being.ProcessBatch(context.Background(), []core.Event{{
		ID:        "wake:test1",
		Source:    "wake",
		Channel:   "internal",
		Kind:      "wake_due",
		Content:   "看看结果并分享给临雀",
		Timestamp: time.Now().UTC(),
	}})

	if len(ch.sent) != 1 {
		t.Fatalf("expected 1 message sent to master, got %d", len(ch.sent))
	}
	if ch.sent[0].Channel != "qq:private:10001" || len(ch.sent[0].FilePaths) != 1 {
		t.Fatalf("unexpected outgoing message: %+v", ch.sent[0])
	}
	if _, err := os.Stat(ch.sent[0].FilePaths[0]); err != nil {
		t.Fatalf("expected artifact file to exist: %v", err)
	}
}

func TestActiveWindowContinuityAmbientGlanceAndBoundedBotBanter(t *testing.T) {
	replyArgs := func(text string) string {
		b, _ := json.Marshal(map[string]any{"text": text})
		return string(b)
	}

	// 1. Active Window: human mentions Yuebai -> she replies in 1 LLM call (fast exit) ->
	// human follows up WITHOUT @ -> still replies seamlessly in 1 LLM call!
	prov := &scriptProvider{replies: []*llm.ChatResult{
		{ToolCalls: []llm.ToolCall{{ID: "c1", Name: "send_message", Arguments: replyArgs("我看啦，左下角偏冷")}}},
		{ToolCalls: []llm.ToolCall{{ID: "c2", Name: "send_message", Arguments: replyArgs("调暖一点更好看喵")}}},
	}}
	being, ch := newTestBeing(t, prov)

	being.ProcessBatch(context.Background(), []core.Event{{
		ID: "g1", Source: "qq", Channel: "qq:group:100",
		Actor: core.Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind: "message", Content: "月白帮我看看这张图", AddressedToSelf: true, Timestamp: time.Now().UTC(),
	}})
	being.ProcessBatch(context.Background(), []core.Event{{
		ID: "g2", Source: "qq", Channel: "qq:group:100",
		Actor: core.Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind: "message", Content: "那我调暖一点行不行？", AddressedToSelf: false, Timestamp: time.Now().UTC(),
	}})
	if len(ch.sent) != 2 || prov.calls != 2 {
		t.Fatalf("expected 2 continuous 1-round replies, got sent=%d calls=%d", len(ch.sent), prov.calls)
	}

	// 2. Ambient Lurking + Cheap Glance: 0 LLM calls until GlanceMinMessages, then glance JOIN triggers reply.
	prov2 := &scriptProvider{replies: []*llm.ChatResult{
		{Content: "JOIN"}, // glance response
		{ToolCalls: []llm.ToolCall{{ID: "c3", Name: "send_message", Arguments: replyArgs("这个我也想看看")}}},
	}}
	being2, ch2 := newTestBeing(t, prov2)
	being2.Config.Loop.GlanceMinMessages = 3
	being2.Guard = core.NewGuard(core.GuardOptions{
		ActiveWindow:        4 * time.Minute,
		GlanceMinMessages:   3,
		GlanceCooldown:      time.Second,
		GroupProactiveLimit: 2,
		GroupProactiveGap:   time.Second,
		MaxBotChain:         2,
	})

	for i := 1; i <= 2; i++ {
		being2.ProcessBatch(context.Background(), []core.Event{{
			ID: "a" + string(rune('0'+i)), Source: "qq", Channel: "qq:group:200",
			Actor: core.Actor{ID: "20002", Name: "群友"}, Kind: "message", Content: "闲聊中", Timestamp: time.Now().UTC(),
		}})
	}
	if prov2.calls != 0 {
		t.Fatalf("expected 0 LLM calls while lurking below threshold, got %d", prov2.calls)
	}
	// 3rd message crosses threshold -> glance -> JOIN -> main loop replies!
	being2.ProcessBatch(context.Background(), []core.Event{{
		ID: "a3", Source: "qq", Channel: "qq:group:200",
		Actor: core.Actor{ID: "20002", Name: "群友"}, Kind: "message", Content: "今天临雀折腾的新项目好酷", Timestamp: time.Now().UTC(),
	}})
	if len(ch2.sent) != 1 {
		t.Fatalf("expected 1 reply after glance JOIN, got %d", len(ch2.sent))
	}

	// 3. Bounded Bot Banter: another bot can banter for MaxBotChain=2 rounds, 3rd consecutive bot message is paused until human speaks.
	prov3 := &scriptProvider{replies: []*llm.ChatResult{
		{ToolCalls: []llm.ToolCall{{ID: "b1", Name: "send_message", Arguments: replyArgs("yuki你又在算卦啦")}}},
		{ToolCalls: []llm.ToolCall{{ID: "b2", Name: "send_message", Arguments: replyArgs("才不信你的水雷屯")}}},
		{ToolCalls: []llm.ToolCall{{ID: "b3", Name: "send_message", Arguments: replyArgs("临雀来评评理")}}},
	}}
	being3, ch3 := newTestBeing(t, prov3)

	// Round 1 & 2 from BOT yuki -> both get playful replies.
	for i, txt := range []string{"月白快来抽一签", "月白你今天运势超旺"} {
		being3.ProcessBatch(context.Background(), []core.Event{{
			ID: "bot" + string(rune('1'+i)), Source: "qq", Channel: "qq:group:300",
			Actor: core.Actor{ID: "99999", Name: "BOT yuki", IsBot: true},
			Kind: "message", Content: txt, AddressedToSelf: true, Timestamp: time.Now().UTC(),
		}})
	}
	// Round 3 from BOT yuki with NO human in between -> must NOT trigger infinite ping-pong!
	being3.ProcessBatch(context.Background(), []core.Event{{
		ID: "bot3", Source: "qq", Channel: "qq:group:300",
		Actor: core.Actor{ID: "99999", Name: "BOT yuki", IsBot: true},
		Kind: "message", Content: "月白别跑呀", AddressedToSelf: true, Timestamp: time.Now().UTC(),
	}})
	if len(ch3.sent) != 2 {
		t.Fatalf("expected bounded bot banter to cap at 2 replies, got %d", len(ch3.sent))
	}

	// Once a human chimes in, botChain resets and conversation resumes normally!
	being3.ProcessBatch(context.Background(), []core.Event{{
		ID: "hum1", Source: "qq", Channel: "qq:group:300",
		Actor: core.Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind: "message", Content: "你们俩别斗嘴啦月白", AddressedToSelf: true, Timestamp: time.Now().UTC(),
	}})
	if len(ch3.sent) != 3 {
		t.Fatalf("expected human message to resume conversation (3 total), got %d", len(ch3.sent))
	}
}

func TestStickerCaptionCacheAndUnaddressedFollowUpCap(t *testing.T) {
	replyArgs := func(text string) string {
		b, _ := json.Marshal(map[string]any{"text": text})
		return string(b)
	}

	// 1. Standalone sticker in group chat: captioned once, cached to disk, NO reply sent,
	// and second identical sticker uses cache with 0 LLM calls.
	prov := &scriptProvider{replies: []*llm.ChatResult{
		{Content: "一只白猫举着牌子写着驳回，表达玩笑式拒绝"},
	}}
	being, ch := newTestBeing(t, prov)
	stickerPath := filepath.Join(being.Config.DataDir, "media_cache", "test_sticker.png")
	if err := os.WriteFile(stickerPath, []byte("fake-sticker-bytes-v1"), 0o644); err != nil {
		t.Fatal(err)
	}

	being.ProcessBatch(context.Background(), []core.Event{{
		ID: "st1", Source: "qq", Channel: "qq:group:500",
		Actor: core.Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind: "message", Content: "",
		Media:     []core.MediaAttachment{{Kind: "sticker", Path: stickerPath}},
		Timestamp: time.Now().UTC(),
	}})
	being.WaitStickerCaptions()
	if len(ch.sent) != 0 || prov.calls != 1 {
		t.Fatalf("expected 0 replies and 1 async caption LLM call for first sticker, got sent=%d calls=%d", len(ch.sent), prov.calls)
	}
	// Same sticker sent again -> cache hit, 0 LLM calls, still 0 replies!
	being.ProcessBatch(context.Background(), []core.Event{{
		ID: "st2", Source: "qq", Channel: "qq:group:500",
		Actor: core.Actor{ID: "20002", Name: "群友"},
		Kind: "message", Content: "",
		Media:     []core.MediaAttachment{{Kind: "sticker", Path: stickerPath}},
		Timestamp: time.Now().UTC(),
	}})
	being.WaitStickerCaptions()
	if len(ch.sent) != 0 || prov.calls != 1 {
		t.Fatalf("expected cache hit (still 1 LLM call) and 0 replies, got sent=%d calls=%d", len(ch.sent), prov.calls)
	}

	// 2. Unaddressed bystander cap (default=1): 1 addressed + 1 unaddressed bystander reply -> 2nd bystander exits Active Window (0 LLM calls).
	prov2 := &scriptProvider{replies: []*llm.ChatResult{
		{ToolCalls: []llm.ToolCall{{ID: "u1", Name: "send_message", Arguments: replyArgs("收到喵")}}},
		{ToolCalls: []llm.ToolCall{{ID: "u2", Name: "send_message", Arguments: replyArgs("续话1")}}},
		{ToolCalls: []llm.ToolCall{{ID: "u3", Name: "send_message", Arguments: replyArgs("不应触发")}}},
	}}
	being2, ch2 := newTestBeing(t, prov2)

	being2.ProcessBatch(context.Background(), []core.Event{{
		ID: "m0", Source: "qq", Channel: "qq:group:600",
		Actor: core.Actor{ID: "10001", Name: "临雀"}, Kind: "message",
		Content: "月白在嘛", AddressedToSelf: true, Timestamp: time.Now().UTC(),
	}})
	for i, txt := range []string{"第一句路人续话", "第二句路人不应再触发"} {
		being2.ProcessBatch(context.Background(), []core.Event{{
			ID: "m" + string(rune('1'+i)), Source: "qq", Channel: "qq:group:600",
			Actor: core.Actor{ID: "20002", Name: "群友"}, Kind: "message",
			Content: txt, AddressedToSelf: false, Timestamp: time.Now().UTC(),
		}})
	}
	if len(ch2.sent) != 2 || prov2.calls != 2 {
		t.Fatalf("expected 1 addressed + 1 unaddressed bystander reply (cap=1), got sent=%d calls=%d", len(ch2.sent), prov2.calls)
	}

	// 2b. Partner unaddressed follow-ups cap at 3 (no infinite renewal loop).
	prov2b := &scriptProvider{replies: []*llm.ChatResult{
		{ToolCalls: []llm.ToolCall{{ID: "p0", Name: "send_message", Arguments: replyArgs("在喵")}}},
		{ToolCalls: []llm.ToolCall{{ID: "p1", Name: "send_message", Arguments: replyArgs("追问1")}}},
		{ToolCalls: []llm.ToolCall{{ID: "p2", Name: "send_message", Arguments: replyArgs("追问2")}}},
		{ToolCalls: []llm.ToolCall{{ID: "p3", Name: "send_message", Arguments: replyArgs("追问3")}}},
		{ToolCalls: []llm.ToolCall{{ID: "p4", Name: "send_message", Arguments: replyArgs("第4句未点名不应再无限续杯")}}},
	}}
	being2b, ch2b := newTestBeing(t, prov2b)
	being2b.ProcessBatch(context.Background(), []core.Event{{
		ID: "pm0", Source: "qq", Channel: "qq:group:601",
		Actor: core.Actor{ID: "10001", Name: "临雀"}, Kind: "message",
		Content: "月白聊两句", AddressedToSelf: true, Timestamp: time.Now().UTC(),
	}})
	for i := 1; i <= 4; i++ {
		being2b.ProcessBatch(context.Background(), []core.Event{{
			ID: "pm" + string(rune('0'+i)), Source: "qq", Channel: "qq:group:601",
			Actor: core.Actor{ID: "10001", Name: "临雀"}, Kind: "message",
			Content: "继续聊", AddressedToSelf: false, Timestamp: time.Now().UTC(),
		}})
	}
	if len(ch2b.sent) != 4 || prov2b.calls != 4 {
		t.Fatalf("expected 1 addressed + 3 partner follow-ups (cap=3), got sent=%d calls=%d", len(ch2b.sent), prov2b.calls)
	}

	// 3. Parallel group threads (Shenzhou rocket regression test):
	// Master asks Yuebai -> bystander @mentions another bot -> another bot replies to bystander ->
	// Master follows up WITHOUT @ -> Yuebai MUST still reply, while ignoring the side-thread (0 extra LLM calls)!
	prov3 := &scriptProvider{replies: []*llm.ChatResult{
		{ToolCalls: []llm.ToolCall{{ID: "s1", Name: "send_message", Arguments: replyArgs("载荷专家负责操作空间站实验设备喵")}}},
		{ToolCalls: []llm.ToolCall{{ID: "s2", Name: "send_message", Arguments: replyArgs("升空段基本都是全自动飞的喵")}}},
	}}
	being3, ch3 := newTestBeing(t, prov3)

	being3.ProcessBatch(context.Background(), []core.Event{{
		ID: "sz1", Source: "qq", Channel: "qq:group:700",
		Actor: core.Actor{ID: "10001", Name: "临雀", IsMaster: true}, Kind: "message",
		Content: "月白，载荷专家是什么意思", AddressedToSelf: true, Timestamp: time.Now().UTC(),
	}})
	// Side thread: bystander @mentions Yuki, then Yuki replies to bystander (NOT Yuebai)
	being3.ProcessBatch(context.Background(), []core.Event{{
		ID: "sz2", Source: "qq", Channel: "qq:group:700",
		Actor: core.Actor{ID: "30003", Name: "前前前世"}, Kind: "message",
		Content: "@3580583831 就不能是变帅了吗", AddressedToOther: true, Timestamp: time.Now().UTC(),
	}})
	being3.ProcessBatch(context.Background(), []core.Event{{
		ID: "sz3", Source: "qq", Channel: "qq:group:700",
		Actor: core.Actor{ID: "3580583831", Name: "BOT yuki", IsBot: true}, Kind: "message",
		Content: "前前哥哥脸皮倒是变厚不少呢", Timestamp: time.Now().UTC(),
	}})
	if prov3.calls != 1 {
		t.Fatalf("expected side-thread (@other + unaddressed bot) to consume 0 LLM calls, got %d", prov3.calls)
	}
	// Master follows up without mentioning Yuebai -> dedicated partner window MUST wake her!
	being3.ProcessBatch(context.Background(), []core.Event{{
		ID: "sz4", Source: "qq", Channel: "qq:group:700",
		Actor: core.Actor{ID: "10001", Name: "临雀", IsMaster: true}, Kind: "message",
		Content: "那神舟火箭上天需要人为操控吗", AddressedToSelf: false, Timestamp: time.Now().UTC(),
	}})
	if len(ch3.sent) != 2 || prov3.calls != 2 {
		t.Fatalf("expected master follow-up to wake Yuebai seamlessly, got sent=%d calls=%d", len(ch3.sent), prov3.calls)
	}
}

type unboundCaptionProvider struct {
	mu     sync.Mutex
	models []string
}

func (p *unboundCaptionProvider) Chat(_ context.Context, req llm.ChatRequest) (*llm.ChatResult, error) {
	p.mu.Lock()
	p.models = append(p.models, req.Model)
	p.mu.Unlock()
	return nil, &llm.Error{Code: "UPSTREAM_ERROR", StatusCode: 400, Message: "task image_caption is not configured"}
}

func (p *unboundCaptionProvider) GenerateImage(_ context.Context, _ llm.ImageRequest) (*llm.ImageResult, error) {
	return &llm.ImageResult{Bytes: []byte("\x89PNG\r\n\x1a\nfake"), MimeType: "image/png"}, nil
}

func TestAsyncStickerCaptionUnboundPausesWithoutChatFallback(t *testing.T) {
	prov := &unboundCaptionProvider{}
	being, _ := newTestBeing(t, prov)
	being.Config.LLM.ChatTask = "response_generate"
	being.Config.LLM.CaptionTask = "image_caption"

	st1 := filepath.Join(being.Config.DataDir, "media_cache", "u1.png")
	st2 := filepath.Join(being.Config.DataDir, "media_cache", "u2.png")
	_ = os.WriteFile(st1, []byte("sticker-unbound-1"), 0o644)
	_ = os.WriteFile(st2, []byte("sticker-unbound-2"), 0o644)

	being.ProcessBatch(context.Background(), []core.Event{{
		ID: "ub1", Source: "qq", Channel: "qq:group:888",
		Actor: core.Actor{ID: "20002", Name: "群友"}, Kind: "message",
		Media: []core.MediaAttachment{{Kind: "sticker", Path: st1}}, Timestamp: time.Now().UTC(),
	}})
	being.WaitStickerCaptions()

	being.ProcessBatch(context.Background(), []core.Event{{
		ID: "ub2", Source: "qq", Channel: "qq:group:888",
		Actor: core.Actor{ID: "20002", Name: "群友"}, Kind: "message",
		Media: []core.MediaAttachment{{Kind: "sticker", Path: st2}}, Timestamp: time.Now().UTC(),
	}})
	being.WaitStickerCaptions()

	prov.mu.Lock()
	got := append([]string(nil), prov.models...)
	prov.mu.Unlock()
	if len(got) != 1 || got[0] != "image_caption" {
		t.Fatalf("expected exactly 1 probe to image_caption with no chat_task fallback and 30m pause, got %v", got)
	}
}

type asyncImgAndTaskProvider struct {
	mu       sync.Mutex
	chatSeq  int
	imgCalls int
}

func (p *asyncImgAndTaskProvider) Chat(_ context.Context, req llm.ChatRequest) (*llm.ChatResult, error) {
	p.mu.Lock()
	p.chatSeq++
	n := p.chatSeq
	p.mu.Unlock()

	if n == 1 {
		// Main turn: call generate_image(async=true, caption="画好啦喵") directly
		b, _ := json.Marshal(map[string]any{
			"prompt":  "cute catgirl knight",
			"async":   true,
			"caption": "画好啦喵！",
		})
		return &llm.ChatResult{
			ToolCalls: []llm.ToolCall{{ID: "g1", Name: "generate_image", Arguments: string(b)}},
		}, nil
	}
	return &llm.ChatResult{Content: "整理完毕：找到4张参考图保存在 ~/downloads/"}, nil
}

func (p *asyncImgAndTaskProvider) GenerateImage(_ context.Context, _ llm.ImageRequest) (*llm.ImageResult, error) {
	p.mu.Lock()
	p.imgCalls++
	p.mu.Unlock()
	time.Sleep(40 * time.Millisecond)
	return &llm.ImageResult{Bytes: []byte("\x89PNG\r\n\x1a\nimg"), MimeType: "image/png"}, nil
}

func TestAsyncGenerateImageDirectDeliverAndSpawnTask(t *testing.T) {
	prov := &asyncImgAndTaskProvider{}
	being, ch := newTestBeing(t, prov)

	// 1. Async generate_image with caption: ProcessBatch returns immediately without waiting for image gen,
	// and background worker delivers image directly with 0 post-image LLM calls!
	start := time.Now()
	being.ProcessBatch(context.Background(), []core.Event{{
		ID: "ig1", Source: "qq", Channel: "qq:group:999",
		Actor: core.Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind: "message", Content: "月白画张骑士图", AddressedToSelf: true, Timestamp: time.Now().UTC(),
	}})
	if elapsed := time.Since(start); elapsed > 200*time.Millisecond {
		t.Fatalf("expected async generate_image turn to return immediately, took %v", elapsed)
	}
	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		ch.mu.Lock()
		n := len(ch.sent)
		ch.mu.Unlock()
		if n >= 1 {
			break
		}
		time.Sleep(20 * time.Millisecond)
	}
	ch.mu.Lock()
	if len(ch.sent) != 1 || ch.sent[0].Text != "画好啦喵！" || len(ch.sent[0].ImagePaths) != 1 {
		ch.mu.Unlock()
		t.Fatalf("expected direct async image delivery, got %+v", ch.sent)
	}
	prov.mu.Lock()
	chatCalls := prov.chatSeq
	imgCalls := prov.imgCalls
	prov.mu.Unlock()
	if chatCalls != 1 || imgCalls != 1 {
		t.Fatalf("expected 1 chat call (0 post-image LLM round-trip) and 1 image call, got chat=%d img=%d", chatCalls, imgCalls)
	}

	ch.mu.Unlock()

	// 2. Background spawn_task executes off-loop and submits job_done back to the channel
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go func() { _ = being.Run(ctx) }()

	if !being.AcquireBackgroundSlot() {
		t.Fatal("expected free background slot")
	}
	being.RunBackgroundTask(core.BackgroundTaskRequest{
		TaskID:          "task-unit-1",
		Goal:            "搜集资料并总结",
		TargetChannel:   "qq:group:999",
		TriggerActor:    "临雀",
		TriggerActorID:  "10001",
		TriggerIsMaster: true,
		DirectTrigger:   true,
		MaxSteps:        4,
	})
	deadline2 := time.Now().Add(2 * time.Second)
	var foundJobDone bool
	for time.Now().Before(deadline2) {
		evs, _ := being.Store.RecentChannelEvents("qq:group:999", 10)
		for _, e := range evs {
			if e.ID == "jobdone:task-unit-1" && e.Kind == "job_done" {
				foundJobDone = true
				break
			}
		}
		if foundJobDone {
			break
		}
		time.Sleep(20 * time.Millisecond)
	}
	if !foundJobDone {
		t.Fatalf("expected jobdone:task-unit-1 event persisted via Run() loop")
	}
}

type failingWakeProvider struct {
	err error
}

func (p *failingWakeProvider) Chat(_ context.Context, _ llm.ChatRequest) (*llm.ChatResult, error) {
	return nil, p.err
}

func (p *failingWakeProvider) GenerateImage(_ context.Context, _ llm.ImageRequest) (*llm.ImageResult, error) {
	return nil, p.err
}

func TestWakeDueRetriesBoundedlyOnLLMFailure(t *testing.T) {
	prov := &failingWakeProvider{err: &llm.Error{Code: "UPSTREAM_ERROR", StatusCode: 503, Message: "auth_unavailable"}}
	being, _ := newTestBeing(t, prov)

	// 1. Initial wake_due fails -> schedules retry:1:<base>
	being.ProcessBatch(context.Background(), []core.Event{{
		ID:        "wake:morning-1",
		Source:    "wake",
		Channel:   "internal",
		Actor:     core.Actor{ID: "self", Name: "月白"},
		Kind:      "wake_due",
		Content:   "08:30 晨间自唤醒：提醒临雀带伞",
		Timestamp: time.Now().UTC(),
	}})
	pending, err := being.Store.ListPendingWakes()
	if err != nil || len(pending) != 1 || pending[0].ID != "retry:1:morning-1" {
		t.Fatalf("expected retry:1:morning-1 scheduled, got %+v err=%v", pending, err)
	}
	if pending[0].Note != "08:30 晨间自唤醒：提醒临雀带伞" {
		t.Fatalf("expected original note preserved, got %q", pending[0].Note)
	}

	// 2. Retry #3 fails -> reached max retries (3), must NOT schedule retry:4
	_, _ = being.Store.CancelWake("retry:1:morning-1")
	being.ProcessBatch(context.Background(), []core.Event{{
		ID:        "wake:retry:3:morning-1",
		Source:    "wake",
		Channel:   "internal",
		Actor:     core.Actor{ID: "self", Name: "月白"},
		Kind:      "wake_due",
		Content:   "08:30 晨间自唤醒：提醒临雀带伞",
		Timestamp: time.Now().UTC(),
	}})
	pending2, err := being.Store.ListPendingWakes()
	if err != nil || len(pending2) != 0 {
		t.Fatalf("expected no further retries after attempt 3, got %+v err=%v", pending2, err)
	}
}

type capturePromptProvider struct {
	mu      sync.Mutex
	prompts []string
	imgHold chan struct{}
	imgDone chan struct{}
}

func (p *capturePromptProvider) Chat(_ context.Context, req llm.ChatRequest) (*llm.ChatResult, error) {
	p.mu.Lock()
	idx := len(p.prompts)
	var lastText string
	if len(req.Messages) > 0 {
		if s, ok := req.Messages[len(req.Messages)-1].Content.(string); ok {
			lastText = s
		}
	}
	p.prompts = append(p.prompts, lastText)
	p.mu.Unlock()

	if idx == 0 {
		return &llm.ChatResult{
			ToolCalls: []llm.ToolCall{{
				ID:        "c1",
				Name:      "generate_image",
				Arguments: `{"prompt":"月白版呆萌小黄团子","async":true,"caption":"出炉啦喵~"}`,
			}},
		}, nil
	}
	return &llm.ChatResult{Content: "看到了正在后台画图，就不重复画啦"}, nil
}

func (p *capturePromptProvider) GenerateImage(_ context.Context, _ llm.ImageRequest) (*llm.ImageResult, error) {
	<-p.imgHold
	defer close(p.imgDone)
	return &llm.ImageResult{Bytes: []byte("\x89PNG\r\n\x1a\nimg"), MimeType: "image/png"}, nil
}

func TestActiveBackgroundJobsInjectedIntoNextTurn(t *testing.T) {
	prov := &capturePromptProvider{
		imgHold: make(chan struct{}),
		imgDone: make(chan struct{}),
	}
	being, _ := newTestBeing(t, prov)

	// Turn 1 starts async generate_image on qq:group:999 (blocked on imgHold).
	being.ProcessBatch(context.Background(), []core.Event{{
		ID: "bg1", Source: "qq", Channel: "qq:group:999",
		Actor: core.Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind: "message", Content: "月白改成你", AddressedToSelf: true, Timestamp: time.Now().UTC(),
	}})

	// Turn 2 in the SAME channel while image is still generating MUST see the active job notice.
	being.ProcessBatch(context.Background(), []core.Event{{
		ID: "bg2", Source: "qq", Channel: "qq:group:999",
		Actor: core.Actor{ID: "10002", Name: "柚子"},
		Kind: "message", Content: "这团子配上猫耳肯定好玩", AddressedToSelf: true, Timestamp: time.Now().UTC(),
	}})

	// Turn 3 in a DIFFERENT channel MUST NOT see qq:group:999's active job.
	being.ProcessBatch(context.Background(), []core.Event{{
		ID: "bg3", Source: "qq", Channel: "qq:group:888",
		Actor: core.Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind: "message", Content: "月白在干嘛", AddressedToSelf: true, Timestamp: time.Now().UTC(),
	}})

	// Release background image generation and wait for cleanup.
	close(prov.imgHold)
	<-prov.imgDone
	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) && len(being.ActiveBackgroundJobs("qq:group:999")) > 0 {
		time.Sleep(10 * time.Millisecond)
	}
	if got := being.ActiveBackgroundJobs("qq:group:999"); len(got) != 0 {
		t.Fatalf("expected active background jobs cleared after completion, got %+v", got)
	}

	// Turn 4 after completion MUST NOT see the finished job anymore.
	being.ProcessBatch(context.Background(), []core.Event{{
		ID: "bg4", Source: "qq", Channel: "qq:group:999",
		Actor: core.Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind: "message", Content: "月白画完了吗", AddressedToSelf: true, Timestamp: time.Now().UTC(),
	}})

	prov.mu.Lock()
	defer prov.mu.Unlock()
	if len(prov.prompts) != 4 {
		t.Fatalf("expected 4 prompts, got %d", len(prov.prompts))
	}
	if !strings.Contains(prov.prompts[1], "当前正在后台运行的任务") || !strings.Contains(prov.prompts[1], "generate_image") || !strings.Contains(prov.prompts[1], "月白版呆萌小黄团子") {
		t.Fatalf("expected turn 2 on same channel to include active generate_image notice, got:\n%s", prov.prompts[1])
	}
	if strings.Contains(prov.prompts[2], "当前正在后台运行的任务") {
		t.Fatalf("expected turn 3 on different channel NOT to include qq:group:999 active job, got:\n%s", prov.prompts[2])
	}
	if strings.Contains(prov.prompts[3], "当前正在后台运行的任务") {
		t.Fatalf("expected turn 4 after completion NOT to include finished job, got:\n%s", prov.prompts[3])
	}
}

func TestPrivateBotChainGuardPreventsPingPong(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	cfg.Guard.MaxBotChain = 2
	cfg.Guard.BotChainCooldownSeconds = 600

	store, err := memory.OpenStore(dir)
	if err != nil {
		t.Fatalf("open store: %v", err)
	}
	defer store.Close()
	ws, err := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	if err != nil {
		t.Fatalf("new workspace: %v", err)
	}

	replyCall := func(id, text string) *llm.ChatResult {
		args, _ := json.Marshal(map[string]any{"text": text})
		return &llm.ChatResult{
			ToolCalls: []llm.ToolCall{{ID: id, Name: "send_message", Arguments: string(args)}},
		}
	}
	prov := &scriptProvider{
		replies: []*llm.ChatResult{
			replyCall("c1", "不客气喵"),
			replyCall("c2", "车票收好呀"),
			replyCall("c3", "不应触发的第三轮"),
			replyCall("c4", "轩宝我收到啦"),
		},
	}
	being := core.NewBeing(cfg, prov, ws, store, nil)
	tools.RegisterBuiltin(being)
	ch := &mockChannel{}
	being.RegisterChannel(ch)

	now := time.Now().UTC()
	botActor := core.Actor{ID: "3580583831", Name: "BOT yuki", IsBot: true}
	for i, text := range []string{"谢谢月白！", "那我看完来夸你", "真的超好看！"} {
		being.ProcessBatch(context.Background(), []core.Event{{
			ID: "bot-dm-" + string(rune('1'+i)), Source: "qq", Channel: "qq:private:3580583831",
			Actor: botActor, Kind: "message", Content: text, AddressedToSelf: true, Timestamp: now,
		}})
	}
	if prov.calls != 2 {
		t.Fatalf("expected private bot ping-pong to stop after MaxBotChain=2 replies, got %d LLM calls", prov.calls)
	}

	// Human stranger DM on another private channel is unaffected and wakes normally.
	being.ProcessBatch(context.Background(), []core.Event{{
		ID: "human-dm-1", Source: "qq", Channel: "qq:private:2364852749",
		Actor: core.Actor{ID: "2364852749", Name: "L.轩宝-遇健", IsMaster: false, IsBot: false},
		Kind:  "message", Content: "初版发你啦", AddressedToSelf: true, Timestamp: now,
	}})
	if prov.calls != 3 {
		t.Fatalf("expected human stranger DM to wake LLM, got %d total calls", prov.calls)
	}

	// Guard resets cleanly once BotChainCooldown elapses.
	g := core.NewGuard(core.GuardOptions{MaxBotChain: 2, BotChainCooldown: 10 * time.Minute})
	botEv := []core.Event{{Channel: "qq:private:3580583831", Actor: botActor, Kind: "message", Content: "hi"}}
	t0 := time.Date(2026, 12, 24, 21, 0, 0, 0, time.UTC)
	if dec, botOnly := g.DecidePrivateBatch("qq:private:3580583831", botEv, t0); dec != core.DecisionRunMain || !botOnly {
		t.Fatalf("turn 1 should run, got dec=%v botOnly=%v", dec, botOnly)
	}
	g.MarkSpoke("qq:private:3580583831", true, true, true, nil, t0)
	g.MarkSpoke("qq:private:3580583831", true, true, true, nil, t0.Add(time.Second))
	if dec, _ := g.DecidePrivateBatch("qq:private:3580583831", botEv, t0.Add(2*time.Minute)); dec != core.DecisionStoreOnly {
		t.Fatalf("expected cooldown to suppress bot DM, got %v", dec)
	}
	if dec, _ := g.DecidePrivateBatch("qq:private:3580583831", botEv, t0.Add(11*time.Minute)); dec != core.DecisionRunMain {
		t.Fatalf("expected cooldown expiry to reset bot DM guard, got %v", dec)
	}
}
