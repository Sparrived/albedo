package core

import (
	"context"
	"fmt"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

func TestSolarToLunarAndTemporalHorizon(t *testing.T) {
	cases := []struct {
		y, m, d  int
		wantYear int
		wantMon  int
		wantDay  int
		wantLeap bool
		wantFull string
	}{
		{2024, 2, 10, 2024, 1, 1, false, "甲辰年正月初一"},
		{2025, 1, 29, 2025, 1, 1, false, "乙巳年正月初一"},
		{2025, 7, 25, 2025, 6, 1, true, "乙巳年闰六月初一"},
		{2026, 2, 17, 2026, 1, 1, false, "丙午年正月初一"},
		{2026, 12, 31, 2026, 11, 23, false, "丙午年冬月廿三"},
		{2027, 1, 1, 2026, 11, 24, false, "丙午年冬月廿四"},
		{2027, 2, 5, 2026, 12, 29, false, "丙午年腊月廿九"},
		{2027, 2, 6, 2027, 1, 1, false, "丁未年正月初一"},
		{2028, 1, 26, 2028, 1, 1, false, "戊申年正月初一"},
		{2028, 6, 23, 2028, 5, 1, true, "戊申年闰五月初一"},
	}
	for _, tc := range cases {
		got, ok := SolarToLunar(tc.y, tc.m, tc.d)
		if !ok {
			t.Fatalf("SolarToLunar(%04d-%02d-%02d) returned ok=false", tc.y, tc.m, tc.d)
		}
		if got.Year != tc.wantYear || got.Month != tc.wantMon || got.Day != tc.wantDay || got.IsLeap != tc.wantLeap || got.FullString() != tc.wantFull {
			t.Fatalf("SolarToLunar(%04d-%02d-%02d) = %+v (%s), want (%d-%d-%d leap=%v %s)",
				tc.y, tc.m, tc.d, got, got.FullString(), tc.wantYear, tc.wantMon, tc.wantDay, tc.wantLeap, tc.wantFull)
		}
	}

	shanghai := time.FixedZone("CST", 8*3600)
	now := time.Date(2026, 12, 31, 20, 20, 0, 0, shanghai)
	h := FormatTemporalHorizon(now)
	for _, want := range []string{"[时间地平线]", "2026-12-31 周四 20:20", "农历丙午年冬月廿三", "今年第 365/365 天", "01-01 周五(冬月廿四)", "01-07 周四(冬月三十)"} {
		if !strings.Contains(h, want) {
			t.Fatalf("FormatTemporalHorizon missing %q:\n%s", want, h)
		}
	}
	// Must remain purely objective with zero hardcoded holiday scripts.
	for _, forbidden := range []string{"跨年", "元旦", "春节", "新年快乐"} {
		if strings.Contains(h, forbidden) {
			t.Fatalf("FormatTemporalHorizon should not hardcode holiday script %q:\n%s", forbidden, h)
		}
	}
}

func TestShouldTriggerWanderNotStarvedByBriefingsOrBusyDays(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	cfg.Timezone = "Asia/Shanghai"
	cfg.Loop.IdleWanderHours = 3
	cfg.Loop.WanderQuietMinutes = 15

	ws, err := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	if err != nil {
		t.Fatal(err)
	}
	store, err := memory.OpenStore(cfg.DataDir)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()

	being := NewBeing(cfg, nil, ws, store, nil)
	loc := cfg.Location()

	// Previous wander happened at 08:30; briefings ran at 10:00, 12:00, 14:00;
	// real chat happened at 13:40.
	t0830 := time.Date(2026, 12, 31, 8, 30, 0, 0, loc).UTC()
	if err := store.SetMeta("last_wander_at", t0830.Format(time.RFC3339Nano)); err != nil {
		t.Fatal(err)
	}
	for _, hr := range []int{10, 12, 14} {
		ts := time.Date(2026, 12, 31, hr, 0, 0, 0, loc).UTC()
		_ = store.AppendEvent(memory.HistoryEntry{
			ID: fmt.Sprintf("brief-%d", hr), Source: "qq", Channel: "qq:group:100",
			Role: "assistant", ActorID: "self", Kind: "briefing", Content: "news", Timestamp: ts,
		})
	}
	chatAt := time.Date(2026, 12, 31, 13, 40, 0, 0, loc).UTC()
	_ = store.AppendEvent(memory.HistoryEntry{
		ID: "chat-1", Source: "qq", Channel: "qq:group:100",
		Role: "assistant", ActorID: "self", Kind: "message", Content: "我想蹲在群里倒数喵", Timestamp: chatAt,
	})

	// 13:50: only 10 minutes after last chat reply (< 15m quiet gap) -> must wait.
	t1350 := time.Date(2026, 12, 31, 13, 50, 0, 0, loc).UTC()
	if ok, _, _ := being.shouldTriggerWander(t1350, nil, 3*time.Hour); ok {
		t.Fatal("wander must wait during active chat (< 15m quiet gap)")
	}

	// 14:05: 25 minutes after chatAt, 5h35m after last wander, even though briefing fired at 14:00 -> MUST trigger!
	t1405 := time.Date(2026, 12, 31, 14, 5, 0, 0, loc).UTC()
	if ok, quietMins, sinceLast := being.shouldTriggerWander(t1405, nil, 3*time.Hour); !ok || quietMins < 20 || sinceLast < 300 {
		t.Fatalf("expected wander to trigger after quiet gap despite 14:00 briefing, got ok=%v quiet=%d sinceLast=%d", ok, quietMins, sinceLast)
	}

	// Open active window suppresses wander even when quiet gap has elapsed.
	being.Guard.MarkSpoke("qq:group:100", false, true, true, []string{"u1"}, t1405)
	if ok, _, _ := being.shouldTriggerWander(t1405.Add(5*time.Second), nil, 3*time.Hour); ok {
		t.Fatal("wander must not fire while a group Active Window is open")
	}

	// Deep night (03:00) suppresses wander.
	t0300 := time.Date(2027, 1, 1, 3, 0, 0, 0, loc).UTC()
	if ok, _, _ := being.shouldTriggerWander(t0300, nil, 3*time.Hour); ok {
		t.Fatal("wander must not fire during deep-night quiet hours")
	}
}

func TestSocialWarmthAndConsolidationDigestPreserveDaytimeAndMaster(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	cfg.Timezone = "Asia/Shanghai"
	cfg.NapCat.MasterID = "2388389247"

	ws, err := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	if err != nil {
		t.Fatal(err)
	}
	store, err := memory.OpenStore(cfg.DataDir)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()

	being := NewBeing(cfg, nil, ws, store, nil)
	being.RegisterSlashRoute([]string{"/抽卡"}, "http://127.0.0.1:1/slash", nil)
	loc := cfg.Location()

	// Morning private chat with Master.
	t0900 := time.Date(2026, 12, 31, 9, 0, 0, 0, loc).UTC()
	_ = store.AppendEvent(memory.HistoryEntry{
		ID: "m-1", Source: "qq", Channel: "qq:private:2388389247", Role: "user",
		ActorID: "2388389247", ActorName: "临雀", Kind: "message", Content: "今晚第一次一起跨年", Timestamp: t0900,
	})
	_ = store.AppendEvent(memory.HistoryEntry{
		ID: "m-2", Source: "qq", Channel: "qq:private:2388389247", Role: "assistant",
		ActorID: "self", ActorName: "月白", Kind: "message", Content: "本猫记着呢喵", Timestamp: t0900.Add(time.Minute),
	})

	// Afternoon important group exchange at 17:01.
	t1701 := time.Date(2026, 12, 31, 17, 1, 0, 0, loc).UTC()
	_ = store.AppendEvent(memory.HistoryEntry{
		ID: "g-day-1", Source: "qq", Channel: "qq:group:100", Role: "user",
		ActorID: "u-copy", ActorName: "COPY", Kind: "message", Content: "月白，跨年怎么过", Timestamp: t1701,
	})
	_ = store.AppendEvent(memory.HistoryEntry{
		ID: "g-day-2", Source: "qq", Channel: "qq:group:100", Role: "assistant",
		ActorID: "self", ActorName: "月白", Kind: "message", Content: "我想蹲在群里争当第一个喊新年快乐的猫喵", Timestamp: t1701.Add(10 * time.Second),
	})
	// Briefing & slash spam that must be filtered out.
	_ = store.AppendEvent(memory.HistoryEntry{
		ID: "brief-18", Source: "qq", Channel: "qq:group:100", Role: "assistant",
		ActorID: "self", ActorName: "月白", Kind: "briefing", Content: "腾讯新闻科技快讯噪音", Timestamp: t1701.Add(time.Hour),
	})
	_ = store.AppendEvent(memory.HistoryEntry{
		ID: "u-slash-1", Source: "qq", Channel: "qq:group:100", Role: "user",
		ActorID: "u2", ActorName: "群友", Kind: "message", Content: "/抽卡 10", Timestamp: t1701.Add(time.Hour + time.Minute),
	})
	_ = store.AppendEvent(memory.HistoryEntry{
		ID: "slash-1", Source: "qq", Channel: "qq:group:100", Role: "assistant",
		ActorID: "self", ActorName: "月白", Kind: "slash", Content: "【抽卡成功】噪音", Timestamp: t1701.Add(time.Hour + time.Minute + time.Second),
	})

	// 1. Social warmth snapshot at 20:20 shows both Master private & 17:01 group chat, minus briefing/slash.
	warmth := being.BuildSocialWarmthSnapshot(time.Date(2026, 12, 31, 20, 20, 0, 0, loc))
	for _, want := range []string{"[各处近期余温]", "临雀私聊", "今晚第一次一起跨年", "qq:group:100", "争当第一个喊新年快乐"} {
		if !strings.Contains(warmth, want) {
			t.Fatalf("warmth snapshot missing %q:\n%s", want, warmth)
		}
	}
	for _, noise := range []string{"腾讯新闻科技快讯噪音", "/抽卡 10", "【抽卡成功】噪音"} {
		if strings.Contains(warmth, noise) {
			t.Fatalf("warmth snapshot should exclude %q:\n%s", noise, warmth)
		}
	}

	// Flood 140 late-night bystander messages between 22:00 and 00:20 (used to crowd out 17:01 under flat LIMIT 120).
	t2200 := time.Date(2026, 12, 31, 22, 0, 0, 0, loc).UTC()
	for i := 0; i < 140; i++ {
		_ = store.AppendEvent(memory.HistoryEntry{
			ID: fmt.Sprintf("flood-%d", i), Source: "qq", Channel: "qq:group:100", Role: "user",
			ActorID: "bystander", ActorName: "水群路人", Kind: "message",
			Content: fmt.Sprintf("深夜水群第%d条", i), Timestamp: t2200.Add(time.Duration(i) * time.Minute),
		})
	}

	// 2. Consolidation digest at 03:00 still preserves Master private chat AND 17:01 afternoon exchange despite 140 flood msgs!
	t0300 := time.Date(2027, 1, 1, 3, 0, 0, 0, loc).UTC()
	digest, total := being.BuildConsolidationDigest(t0300, loc)
	if total < 140 {
		t.Fatalf("expected total >= 140, got %d", total)
	}
	for _, want := range []string{"今晚第一次一起跨年", "月白，跨年怎么过", "争当第一个喊新年快乐"} {
		if !strings.Contains(digest, want) {
			t.Fatalf("consolidation digest lost important earlier message %q:\n%s", want, digest)
		}
	}
	if strings.Contains(digest, "腾讯新闻科技快讯噪音") || strings.Contains(digest, "【抽卡成功】噪音") {
		t.Fatalf("consolidation digest should filter briefing/slash noise:\n%s", digest)
	}
}

func TestGuardScheduledSendDecoupledFromAmbientGlanceCooldown(t *testing.T) {
	g := NewGuard(GuardOptions{
		GroupProactiveLimit: 1,
		GroupProactiveGap:   5 * time.Minute,
		HushDuration:        30 * time.Minute,
	})
	now := time.Now().UTC()
	ch := "qq:group:1057020972"

	// Ambient glance exhausts hourly proactive quota and sets 5-minute cooldown.
	g.RecordProactiveGroupSend(ch, now)
	if ok, _ := g.AllowSend(ch, false, now.Add(time.Minute)); ok {
		t.Fatal("expected ambient AllowSend to be blocked during proactive cooldown")
	}

	// Deliberate scheduled wake bypasses ambient glance cooldown/quota.
	if ok, reason := g.AllowScheduledSend(ch, now.Add(time.Minute)); !ok {
		t.Fatalf("expected AllowScheduledSend to succeed despite ambient glance cooldown, got %q", reason)
	}
	g.RecordScheduledGroupSend(ch, now.Add(time.Minute))

	// Ambient glance right after a scheduled wake politely respects the 5-minute gap.
	if ok, _ := g.AllowSend(ch, false, now.Add(2*time.Minute)); ok {
		t.Fatal("expected ambient AllowSend to wait after scheduled wake")
	}

	// Explicit group hush still blocks AllowScheduledSend.
	g.NoteIncoming(Event{
		Kind:            "message",
		Channel:         ch,
		AddressedToSelf: true,
		Content:         "月白先安静点",
	})
	if ok, _ := g.AllowScheduledSend(ch, now.Add(3*time.Minute)); ok {
		t.Fatal("expected AllowScheduledSend to still respect explicit group hush")
	}
}

func TestWanderAndMindInjectionKeepSystemPromptStatic(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	cfg.Timezone = "Asia/Shanghai"

	ws, err := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	if err != nil {
		t.Fatal(err)
	}
	store, err := memory.OpenStore(cfg.DataDir)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()

	being := NewBeing(cfg, nil, ws, store, nil)
	sysBefore := being.buildSystemPrompt()

	// Legacy ongoing.md should appear in wander Desk Horizon, NOT in casual chat turns.
	if err := ws.WriteNote("memory/ongoing.md", "- 旧的跟进项", false); err != nil {
		t.Fatal(err)
	}
	now := time.Date(2026, 12, 31, 20, 0, 0, 0, cfg.Location())
	chatMsgs, _ := being.buildTurnMessages([]Event{{
		ID: "ev-chat", Source: "qq", Channel: "qq:group:100", Kind: "message", Content: "hi", Timestamp: now.UTC(),
	}}, now, false, false, nil)
	if strings.Contains(msgText(chatMsgs[len(chatMsgs)-1]), "旧的跟进项") {
		t.Fatal("casual chat turn should not inject legacy ongoing.md")
	}

	wanderMsgs, _ := being.buildTurnMessages([]Event{{
		ID: "wander:123", Source: "wake", Channel: "internal", Kind: "wake_due", Content: "自由空隙", Timestamp: now.UTC(),
	}}, now, false, true, nil)
	wanderUser := msgText(wanderMsgs[len(wanderMsgs)-1])
	for _, want := range []string{"[独处空隙", "[时间地平线]", "[你的惦记本 (memory/ongoing.md)]", "旧的跟进项"} {
		if !strings.Contains(wanderUser, want) {
			t.Fatalf("wander message missing %q:\n%s", want, wanderUser)
		}
	}

	// Writing memory/mind.md injects into volatile tail of both chat & wander turns,
	// without mutating static systemPrompt (preserving upstream KV cache).
	if err := ws.WriteNote("memory/mind.md", "- 跨年零点准备小动画", false); err != nil {
		t.Fatal(err)
	}
	sysAfter := being.buildSystemPrompt()
	if sysBefore != sysAfter {
		t.Fatal("writing memory/mind.md must NOT mutate static systemPrompt")
	}
	chatMsgs2, _ := being.buildTurnMessages([]Event{{
		ID: "ev-chat-2", Source: "qq", Channel: "qq:group:100", Kind: "message", Content: "hi", Timestamp: now.UTC(),
	}}, now, false, false, nil)
	if !strings.Contains(msgText(chatMsgs2[len(chatMsgs2)-1]), "跨年零点准备小动画") {
		t.Fatalf("expected memory/mind.md in volatile tail of chat turn, got:\n%s", msgText(chatMsgs2[len(chatMsgs2)-1]))
	}
}

func msgText(m llm.Message) string {
	switch v := m.Content.(type) {
	case string:
		return v
	case []llm.ContentPart:
		var parts []string
		for _, p := range v {
			if p.Type == "text" {
				parts = append(parts, p.Text)
			}
		}
		return strings.Join(parts, "\n")
	default:
		return ""
	}
}

// Keep unused context import check clean if expanded later.
var _ = context.Background
