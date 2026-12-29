package tools

import (
	"context"
	"encoding/json"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/Sparrived/albedo/internal/channel"
	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/memory"
)

type stubBriefingChannel struct {
	sent []channel.OutgoingMessage
}

func (c *stubBriefingChannel) Name() string { return "qq" }
func (c *stubBriefingChannel) Send(_ context.Context, msg channel.OutgoingMessage) (string, error) {
	c.sent = append(c.sent, msg)
	return "mid-1", nil
}

func TestScheduleWakeRecurringUpdateAndGuardrails(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	cfg.NapCat.Enabled = true
	cfg.NapCat.AllowedGroups = []string{"1057020972"}
	ws, _ := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	store, _ := memory.OpenStore(cfg.DataDir)
	defer store.Close()

	being := core.NewBeing(cfg, nil, ws, store, nil)
	RegisterBuiltin(being)

	tc := &core.TurnContext{
		Being:          being,
		TriggerChannel: "qq:group:1057020972",
		DirectTrigger:  true,
	}

	// 1. Create recurring direct_card wake without explicit at/in_minutes -> auto computes next slot.
	res := being.Tools.Execute(context.Background(), tc, "schedule_wake", `{
		"recur": "daily@08:00,10:00,12:00,14:00,16:00,18:00",
		"exec_cmd": "albedo fetch qqnews -channel tech -limit 12",
		"exec_mode": "direct_card",
		"note": "腾讯科技新闻整点播报"
	}`)
	if res.IsError {
		t.Fatalf("schedule recurring direct_card failed: %s", res.Output)
	}
	pending, _ := store.ListPendingWakes()
	if len(pending) != 1 || pending[0].RecurRule == "" || pending[0].ExecMode != "direct_card" {
		t.Fatalf("unexpected pending wakes: %+v", pending)
	}
	wakeID := pending[0].ID

	// 2. Update same wake in place via id (e.g. Yuebai adjusts hours).
	updPayload, _ := json.Marshal(map[string]any{
		"id":    wakeID,
		"recur": "daily@09:00,12:00,18:00",
	})
	res2 := being.Tools.Execute(context.Background(), tc, "schedule_wake", string(updPayload))
	if res2.IsError {
		t.Fatalf("update recurring wake failed: %s", res2.Output)
	}
	pending, _ = store.ListPendingWakes()
	if len(pending) != 1 || pending[0].ID != wakeID || pending[0].RecurRule != "daily@09:00,12:00,18:00" {
		t.Fatalf("expected in-place update, got %+v", pending)
	}

	// 3. Reject spammy direct_card frequency (<30m).
	badFreq := being.Tools.Execute(context.Background(), tc, "schedule_wake", `{
		"recur": "every:5m",
		"exec_cmd": "albedo fetch qqnews",
		"exec_mode": "direct_card",
		"note": "too fast"
	}`)
	if !badFreq.IsError || !strings.Contains(badFreq.Output, "间隔过短") {
		t.Fatalf("expected frequency rejection, got %+v", badFreq)
	}

	// 4. Reject disallowed group for direct_card.
	badGrp := being.Tools.Execute(context.Background(), tc, "schedule_wake", `{
		"channel": "qq:group:999999999",
		"recur": "daily@08:00",
		"exec_cmd": "albedo fetch qqnews",
		"exec_mode": "direct_card",
		"note": "disallowed"
	}`)
	if !badGrp.IsError || !strings.Contains(badGrp.Output, "白名单") {
		t.Fatalf("expected whitelist rejection, got %+v", badGrp)
	}
}

func TestSendBriefingToolInlineAndHistory(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	ws, _ := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	store, _ := memory.OpenStore(cfg.DataDir)
	defer store.Close()

	being := core.NewBeing(cfg, nil, ws, store, nil)
	ch := &stubBriefingChannel{}
	being.RegisterChannel(ch)
	RegisterBuiltin(being)

	tc := &core.TurnContext{
		Being:          being,
		TriggerChannel: "qq:group:1057020972",
		DirectTrigger:  true,
	}

	res := being.Tools.Execute(context.Background(), tc, "send_briefing", `{
		"title": "腾讯新闻 · 财经",
		"items": [
			{"title": "测试财经一条", "source": "国民经略", "url": "https://news.qq.com/rain/a/test1"}
		]
	}`)
	if res.IsError || !res.EndTurn {
		t.Fatalf("send_briefing failed: %+v", res)
	}
	if len(ch.sent) != 1 || ch.sent[0].Briefing == nil || ch.sent[0].Briefing.Title != "腾讯新闻 · 财经" {
		t.Fatalf("unexpected channel send: %+v", ch.sent)
	}
	hist, _ := store.RecentChannelEvents("qq:group:1057020972", 5)
	if len(hist) != 1 || hist[0].Kind != "briefing" || !strings.Contains(hist[0].Content, "https://news.qq.com/rain/a/test1") {
		t.Fatalf("expected briefing history with URL, got %+v", hist)
	}
	_ = time.Now()
}
