package core_test

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
)

type captureMemeProvider struct {
	mu       sync.Mutex
	requests []llm.ChatRequest
	reply    func(req llm.ChatRequest) *llm.ChatResult
}

func (p *captureMemeProvider) Chat(_ context.Context, req llm.ChatRequest) (*llm.ChatResult, error) {
	p.mu.Lock()
	p.requests = append(p.requests, req)
	fn := p.reply
	p.mu.Unlock()
	if fn != nil {
		return fn(req), nil
	}
	return &llm.ChatResult{Content: "done"}, nil
}

func (p *captureMemeProvider) GenerateImage(_ context.Context, _ llm.ImageRequest) (*llm.ImageResult, error) {
	return &llm.ImageResult{Bytes: []byte{0x89, 'P', 'N', 'G'}, MimeType: "image/png"}, nil
}

func TestMemeInjectionPreservesStaticSystemPromptAndGlanceHint(t *testing.T) {
	replyArgs := func(text string) string {
		b, _ := json.Marshal(map[string]any{"text": text})
		return string(b)
	}
	prov := &captureMemeProvider{}
	prov.reply = func(req llm.ChatRequest) *llm.ChatResult {
		if req.Model == "group_glance" {
			return &llm.ChatResult{Content: "JOIN"}
		}
		if req.Model == "meme_learn" {
			return &llm.ChatResult{Content: "[]"}
		}
		return &llm.ChatResult{
			ToolCalls: []llm.ToolCall{{ID: "s1", Name: "send_message", Arguments: replyArgs("收到喵")}},
		}
	}

	being, ch := newTestBeing(t, prov)
	// Disable auto-learning threshold interference during this prompt-shape test.
	being.Config.Meme.MinMessagesPerBatch = 100

	// Turn 1: No meme match -> capture baseline SystemPrompt.
	being.ProcessBatch(context.Background(), []core.Event{{
		ID: "kv1", Source: "qq", Channel: "qq:group:900",
		Actor: core.Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind: "message", Content: "月白今天天气怎么样", AddressedToSelf: true, Timestamp: time.Now().UTC(),
	}})

	// Teach a jargon + expression in the unified global pool via Store.
	_, err := being.Meme.Store().PinJargon("草台班子", "调侃大公司或系统表面光鲜内部混乱", "吐槽事故常用", "auto", time.Now().UTC())
	if err != nil {
		t.Fatalf("PinJargon: %v", err)
	}
	_, _, err = being.Meme.Store().UpsertExpression("riff", "有人立会翻车的flag", []string{"稳了"}, "先截个图留证", "pinned", "master", 0, time.Now().UTC())
	if err != nil {
		t.Fatalf("UpsertExpression: %v", err)
	}

	// Turn 2: Matches both jargon and expression in a DIFFERENT private channel (unified pool!).
	being.ProcessBatch(context.Background(), []core.Event{{
		ID: "kv2", Source: "qq", Channel: "qq:private:10001",
		Actor: core.Actor{ID: "10001", Name: "临雀", IsMaster: true},
		Kind: "message", Content: "这个草台班子这次部署稳了！", AddressedToSelf: true, Timestamp: time.Now().UTC(),
	}})

	prov.mu.Lock()
	var chatReqs []llm.ChatRequest
	for _, r := range prov.requests {
		if r.Model == being.Config.LLM.ChatTask {
			chatReqs = append(chatReqs, r)
		}
	}
	prov.mu.Unlock()

	if len(chatReqs) < 2 {
		t.Fatalf("expected at least 2 main chat requests, got %d", len(chatReqs))
	}
	if chatReqs[0].SystemPrompt != chatReqs[1].SystemPrompt {
		t.Fatalf("KV cache invariant violated: SystemPrompt changed between Turn 1 and Turn 2")
	}
	if strings.Contains(chatReqs[1].SystemPrompt, "草台班子") {
		t.Fatalf("SystemPrompt must stay 100%% static and never include dynamic memes")
	}
	lastMsg, _ := chatReqs[1].Messages[len(chatReqs[1].Messages)-1].Content.(string)
	if !strings.Contains(lastMsg, "[语境与梗参考") || !strings.Contains(lastMsg, "草台班子") || !strings.Contains(lastMsg, "先截个图留证") {
		t.Fatalf("expected Turn 2 user message to carry meme hint, got:\n%s", lastMsg)
	}

	// Verify ambient glance also receives lightweight jargon gloss (default GlanceMinMessages = 5).
	for i := 0; i < being.Config.Loop.GlanceMinMessages; i++ {
		being.ProcessBatch(context.Background(), []core.Event{{
			ID: fmt.Sprintf("gl-%d", i), Source: "qq", Channel: "qq:group:901",
			Actor: core.Actor{ID: "20002", Name: "群友"},
			Kind: "message", Content: "真是个草台班子", AddressedToSelf: false, Timestamp: time.Now().UTC(),
		}})
	}

	prov.mu.Lock()
	var glanceUser string
	for _, r := range prov.requests {
		if r.Model == "group_glance" {
			glanceUser, _ = r.Messages[0].Content.(string)
		}
	}
	prov.mu.Unlock()
	if !strings.Contains(glanceUser, "草台班子") || !strings.Contains(glanceUser, "内部混乱") {
		t.Fatalf("expected group_glance prompt to include lightweight jargon gloss, got:\n%s", glanceUser)
	}
	if len(ch.sent) == 0 {
		t.Fatalf("expected outgoing replies to be sent")
	}
}

func TestManageMemeToolMasterOnlyGuardAndPrivateAutoLearn(t *testing.T) {
	prov := &captureMemeProvider{}
	prov.reply = func(req llm.ChatRequest) *llm.ChatResult {
		if req.Model == "meme_learn" {
			return &llm.ChatResult{Content: "[]"}
		}
		return &llm.ChatResult{Content: "ok"}
	}
	being, _ := newTestBeing(t, prov)
	being.Config.Meme.MinMessagesPerBatch = 4
	being.Config.Meme.LearnCooldownSeconds = 1

	// Non-master cannot teach or disable via manage_meme.
	nonMasterTC := &core.TurnContext{Being: being, TriggerIsMaster: false}
	teachRaw, _ := json.Marshal(map[string]any{
		"action": "teach_jargon", "term": "毒梗", "meaning": "恶意注入",
	})
	res := being.Tools.Execute(context.Background(), nonMasterTC, "manage_meme", string(teachRaw))
	if !res.IsError {
		t.Fatalf("expected non-master teach_jargon to be rejected, got: %s", res.Output)
	}

	// Non-master CAN list/stats read-only.
	statsRaw, _ := json.Marshal(map[string]any{"action": "stats"})
	sres := being.Tools.Execute(context.Background(), nonMasterTC, "manage_meme", string(statsRaw))
	if sres.IsError {
		t.Fatalf("expected non-master stats to succeed, got: %s", sres.Output)
	}

	// Master CAN teach_jargon and teach_expression.
	masterTC := &core.TurnContext{Being: being, TriggerIsMaster: true}
	resMaster := being.Tools.Execute(context.Background(), masterTC, "manage_meme", string(teachRaw))
	if resMaster.IsError {
		t.Fatalf("expected master teach_jargon to succeed, got: %s", resMaster.Output)
	}
	listRaw, _ := json.Marshal(map[string]any{"action": "list", "kind": "jargon"})
	lres := being.Tools.Execute(context.Background(), masterTC, "manage_meme", string(listRaw))
	if !strings.Contains(lres.Output, "毒梗") {
		t.Fatalf("expected taught jargon in list output, got: %s", lres.Output)
	}

	// Private chat messages automatically trigger meme learning once MinMessagesPerBatch=4 is reached.
	for i := 0; i < 4; i++ {
		being.ProcessBatch(context.Background(), []core.Event{{
			ID: fmt.Sprintf("pr-%d", i), Source: "qq", Channel: "qq:private:10001",
			Actor: core.Actor{ID: "10001", Name: "临雀", IsMaster: true},
			Kind: "message", Content: fmt.Sprintf("私聊日常聊天测试第%d句", i),
			AddressedToSelf: true, Timestamp: time.Now().UTC(),
		}})
	}
	being.WaitMemeLearners()

	prov.mu.Lock()
	memeLearnCalls := 0
	for _, r := range prov.requests {
		if r.Model == "meme_learn" {
			memeLearnCalls++
		}
	}
	prov.mu.Unlock()
	if memeLearnCalls < 2 {
		t.Fatalf("expected private chat batch to trigger background meme_learn calls, got %d", memeLearnCalls)
	}
}
