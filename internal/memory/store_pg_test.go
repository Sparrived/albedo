package memory

import (
	"context"
	"os"
	"strings"
	"testing"
	"time"
)

func resetPGTestTables(t *testing.T, s *Store) {
	t.Helper()
	if s.PGPool() == nil {
		t.Fatal("expected non-nil PGPool")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	_, err := s.PGPool().Exec(ctx, `
		TRUNCATE TABLE events, wakes, jobs, kv, sticker_captions, audit_turns, audit_tool_calls, audit_logs RESTART IDENTITY
	`)
	if err != nil {
		t.Fatalf("truncate pg tables: %v", err)
	}
}

func TestPGStoreEndToEnd(t *testing.T) {
	dsn := strings.TrimSpace(os.Getenv("ALBEDO_TEST_PG_DSN"))
	if dsn == "" {
		t.Skip("set ALBEDO_TEST_PG_DSN (pointing to a disposable test database) to run PG integration tests")
	}

	store, err := OpenStoreWithOptions(t.TempDir(), StoreOptions{
		Backend:     "postgres",
		PostgresDSN: dsn,
	})
	if err != nil {
		t.Fatalf("OpenStoreWithOptions(postgres): %v", err)
	}
	defer store.Close()
	resetPGTestTables(t, store)

	if store.DB() != nil {
		t.Fatal("expected nil SQLite DB in pure postgres mode")
	}
	if store.PGPool() == nil || store.Backend() != "postgres" || store.ReadBackend() != "postgres" {
		t.Fatalf("unexpected store metadata: backend=%s read=%s", store.Backend(), store.ReadBackend())
	}

	base := time.Date(2026, 12, 24, 10, 0, 0, 0, time.UTC)
	media := EncodeMedia([]map[string]any{{"kind": "sticker", "path": "/tmp/cat.webp"}})
	entries := []HistoryEntry{
		{ID: "pg-1", Source: "qq", Channel: "qq:group:100", Role: "user", ActorID: "u1", ActorName: "临雀", Kind: "message", Content: "今天给月白迁移PostgreSQL被动记忆", Timestamp: base},
		{ID: "pg-1", Source: "qq", Channel: "qq:group:100", Role: "user", ActorID: "u1", ActorName: "临雀", Kind: "message", Content: "duplicate must be ignored", Timestamp: base.Add(time.Second)},
		{ID: "pg-2", Source: "qq", Channel: "qq:group:100", Role: "assistant", ActorID: "self", ActorName: "月白", Kind: "message", Content: "收到喵，准备搬进新家！", Timestamp: base.Add(2 * time.Second)},
		{ID: "pg-3", Source: "qq", Channel: "qq:group:100", Role: "user", ActorID: "u2", ActorName: "Alice", Kind: "message", Content: "", MediaJSON: media, Timestamp: base.Add(3 * time.Second)},
	}
	for _, e := range entries {
		if err := store.AppendEvent(e); err != nil {
			t.Fatalf("AppendEvent(%s): %v", e.ID, err)
		}
	}

	if err := store.UpdateEventStickerCaption("pg-3", "/tmp/cat.webp", "一只开心挥爪的小白猫"); err != nil {
		t.Fatalf("UpdateEventStickerCaption: %v", err)
	}

	recent, err := store.RecentChannelEvents("qq:group:100", 10)
	if err != nil || len(recent) != 3 {
		t.Fatalf("RecentChannelEvents: len=%d err=%v", len(recent), err)
	}
	if recent[0].ID != "pg-1" || recent[2].ID != "pg-3" {
		t.Fatalf("unexpected chronological order: %+v", recent)
	}

	after, err := store.ChannelEventsAfterSeq("qq:group:100", recent[0].Seq, 10)
	if err != nil || len(after) != 2 || after[0].ID != "pg-2" {
		t.Fatalf("ChannelEventsAfterSeq: %+v err=%v", after, err)
	}

	// CJK + case-insensitive English search.
	hits, err := store.SearchHistoryWithMedia("postgresql 被动记忆", "qq:group:100", "临雀", base.Add(-time.Minute), false, 10)
	if err != nil || len(hits) != 1 || hits[0].ID != "pg-1" {
		t.Fatalf("SearchHistoryWithMedia CJK: %+v err=%v", hits, err)
	}

	// Media + sticker caption search.
	mediaHits, err := store.SearchHistoryWithMedia("小白猫", "qq:group:100", "", time.Time{}, true, 10)
	if err != nil || len(mediaHits) != 1 || mediaHits[0].ID != "pg-3" {
		t.Fatalf("SearchHistoryWithMedia media: %+v err=%v", mediaHits, err)
	}

	// OR query + Until upper bound.
	orHits, err := store.SearchHistoryWithOptions(HistorySearchOptions{
		Query:   "不存在的词 | 新家 | 被动记忆",
		Channel: "qq:group:100",
		Until:   base.Add(3 * time.Second),
		Limit:   10,
	})
	if err != nil || len(orHits) != 2 || orHits[0].ID != "pg-2" || orHits[1].ID != "pg-1" {
		t.Fatalf("SearchHistoryWithOptions OR+Until: %+v err=%v", orHits, err)
	}

	// Window & meme helpers.
	win, err := store.EventWindowAroundSeq(recent[1].Seq, 1)
	if err != nil || len(win) != 3 {
		t.Fatalf("EventWindowAroundSeq: len=%d err=%v", len(win), err)
	}
	if cnt, err := store.CountUserMessagesAfterSeq("qq:group:100", 0); err != nil || cnt != 2 {
		t.Fatalf("CountUserMessagesAfterSeq: cnt=%d err=%v", cnt, err)
	}
	if chs, err := store.ActiveChatChannelsSince(base.Add(-time.Minute)); err != nil || len(chs) != 1 {
		t.Fatalf("ActiveChatChannelsSince: %+v err=%v", chs, err)
	}
	if lastAct, err := store.LastActivityTime(); err != nil || !lastAct.Equal(base.Add(2*time.Second)) {
		t.Fatalf("LastActivityTime: got %v want %v err=%v", lastAct, base.Add(2*time.Second), err)
	}

	// Meta KV.
	if err := store.SetMeta("last_consolidated_date", "2026-12-24"); err != nil {
		t.Fatalf("SetMeta: %v", err)
	}
	if v, err := store.GetMeta("last_consolidated_date"); err != nil || v != "2026-12-24" {
		t.Fatalf("GetMeta: got %q err=%v", v, err)
	}

	// Wakes.
	if err := store.ScheduleWake(Wake{ID: "w-due", DueAt: base, Channel: "internal", Note: "now", CreatedAt: base}); err != nil {
		t.Fatalf("ScheduleWake w-due: %v", err)
	}
	if err := store.ScheduleWake(Wake{ID: "w-later", DueAt: base.Add(time.Hour), Channel: "internal", Note: "later", CreatedAt: base}); err != nil {
		t.Fatalf("ScheduleWake w-later: %v", err)
	}
	claimed, err := store.ClaimDueWakes(base.Add(time.Second))
	if err != nil || len(claimed) != 1 || claimed[0].ID != "w-due" {
		t.Fatalf("ClaimDueWakes: %+v err=%v", claimed, err)
	}
	if ok, err := store.CancelWake("w-later"); err != nil || !ok {
		t.Fatalf("CancelWake: ok=%v err=%v", ok, err)
	}

	// Jobs (including invalid UTF-8 + NUL bytes from shell output).
	dirtyOut := "ok\x00" + string([]byte{0xff, 0xfe}) + "done"
	if err := store.SaveJob(BackgroundJob{ID: "j1", Command: "echo hi", Channel: "internal", Status: "done", Output: dirtyOut, StartedAt: base, EndedAt: base.Add(time.Second)}); err != nil {
		t.Fatalf("SaveJob with dirty UTF-8/NUL: %v", err)
	}

	// Briefing and slash fast-path events must not reset LastActivityTime or LastChatReplyTime.
	if err := store.AppendEvent(HistoryEntry{
		ID: "brief-pg-1", Source: "qq", Channel: "qq:group:100", Role: "assistant", ActorID: "self", Kind: "briefing", Content: "tech digest", Timestamp: base.Add(time.Hour),
	}); err != nil {
		t.Fatalf("AppendEvent briefing: %v", err)
	}
	if err := store.AppendEvent(HistoryEntry{
		ID: "slash-pg-1", Source: "qq", Channel: "qq:group:100", Role: "assistant", ActorID: "self", Kind: "slash", Content: "gacha result", Timestamp: base.Add(2 * time.Hour),
	}); err != nil {
		t.Fatalf("AppendEvent slash: %v", err)
	}
	if lastAct, err := store.LastActivityTime(); err != nil || !lastAct.Equal(base.Add(2*time.Second)) {
		t.Fatalf("LastActivityTime after briefing/slash: got %v want %v err=%v", lastAct, base.Add(2*time.Second), err)
	}
	if lastReply, err := store.LastChatReplyTime(); err != nil || !lastReply.Equal(base.Add(2*time.Second)) {
		t.Fatalf("LastChatReplyTime after briefing/slash: got %v want %v err=%v", lastReply, base.Add(2*time.Second), err)
	}
	if chChat, err := store.RecentChannelChatSince("qq:group:100", base.Add(-time.Minute), 20); err != nil || len(chChat) != 3 {
		t.Fatalf("RecentChannelChatSince should exclude briefing/slash: got %d err=%v", len(chChat), err)
	}

	// Sticker captions cache in PG mode.
	dir := t.TempDir()
	cache := NewStickerCaptionCacheWithStore(dir, store)
	cache.Set("deadbeef", "开心眨眼")
	cache2 := NewStickerCaptionCacheWithStore(dir, store)
	if got := cache2.Get("deadbeef"); got != "开心眨眼" {
		t.Fatalf("PG sticker caption reload: got %q", got)
	}

	// Audit turns, tool calls, events, trace replay, stats, and pruning in PG mode.
	if err := store.UpsertAuditTurn(AuditTurn{
		TraceID:     "pg-turn-1",
		RootTraceID: "pg-turn-1",
		Kind:        "turn",
		Source:      "qq",
		TriggerKind: "message",
		Channel:     "qq:group:100",
		ActorID:     "u1",
		ActorName:   "临雀",
		Status:      "ok",
		Steps:       1,
		ToolCount:   1,
		ToolsJSON:   `["send_message"]`,
		TotalTokens: 320,
		StartedAt:   base,
		EndedAt:     base.Add(time.Second),
	}); err != nil {
		t.Fatalf("PG UpsertAuditTurn: %v", err)
	}
	if err := store.AppendAuditToolCall(AuditToolCall{
		TraceID:       "pg-turn-1",
		RootTraceID:   "pg-turn-1",
		Runner:        "main",
		ToolName:      "send_message",
		ResolvedTool:  "send_message",
		ToolGroup:     "core",
		Channel:       "qq:group:100",
		ArgumentsJSON: `{"text":"hi"}`,
		OutputText:    "ok\x00" + string([]byte{0xff}),
		OutputBytes:   4,
		Status:        "ok",
		DurationMs:    25,
		StartedAt:     base.Add(100 * time.Millisecond),
	}); err != nil {
		t.Fatalf("PG AppendAuditToolCall: %v", err)
	}
	if err := store.AppendAuditEvent(AuditEvent{
		TraceID:     "pg-turn-1",
		RootTraceID: "pg-turn-1",
		Category:    "llm",
		Action:      "chat_call",
		Channel:     "qq:group:100",
		Target:      "response_generate",
		Status:      "ok",
		DurationMs:  150,
		Summary:     "pg step 0",
		Timestamp:   base.Add(50 * time.Millisecond),
	}); err != nil {
		t.Fatalf("PG AppendAuditEvent: %v", err)
	}
	tr, err := store.GetAuditTrace("pg-turn-1")
	if err != nil || len(tr.Turns) != 1 || len(tr.ToolCalls) != 1 || len(tr.Events) != 1 {
		t.Fatalf("PG GetAuditTrace: %+v err=%v", tr, err)
	}
	st, err := store.AuditStats(base.Add(-time.Minute))
	if err != nil || st.TurnCount != 1 || st.ToolCallCount != 1 || st.EventCount != 1 {
		t.Fatalf("PG AuditStats: %+v err=%v", st, err)
	}
	if removed, err := store.PruneAuditBefore(base.Add(time.Hour)); err != nil || removed != 3 {
		t.Fatalf("PG PruneAuditBefore: removed=%d err=%v", removed, err)
	}
}

func TestDualStoreKeepsSQLiteAndPGAligned(t *testing.T) {
	dsn := strings.TrimSpace(os.Getenv("ALBEDO_TEST_PG_DSN"))
	if dsn == "" {
		t.Skip("set ALBEDO_TEST_PG_DSN (pointing to a disposable test database) to run dual integration tests")
	}

	dir := t.TempDir()
	dual, err := OpenStoreWithOptions(dir, StoreOptions{
		Backend:     "dual",
		ReadBackend: "sqlite",
		PostgresDSN: dsn,
	})
	if err != nil {
		t.Fatalf("OpenStoreWithOptions(dual): %v", err)
	}
	defer dual.Close()
	resetPGTestTables(t, dual)

	now := time.Date(2026, 12, 24, 12, 0, 0, 0, time.UTC)
	for i := 1; i <= 3; i++ {
		if err := dual.AppendEvent(HistoryEntry{
			ID:        "dual-" + string(rune('0'+i)),
			Source:    "qq",
			Channel:   "qq:group:200",
			Role:      "user",
			ActorID:   "u1",
			ActorName: "临雀",
			Kind:      "message",
			Content:   "双写一致性测试",
			Timestamp: now.Add(time.Duration(i) * time.Second),
		}); err != nil {
			t.Fatalf("dual AppendEvent #%d: %v", i, err)
		}
	}
	if err := dual.ScheduleWake(Wake{ID: "dw-1", DueAt: now, Channel: "internal", Note: "dual wake", CreatedAt: now}); err != nil {
		t.Fatalf("dual ScheduleWake: %v", err)
	}
	claimed, err := dual.ClaimDueWakes(now.Add(time.Second))
	if err != nil || len(claimed) != 1 {
		t.Fatalf("dual ClaimDueWakes: %+v err=%v", claimed, err)
	}

	// Open pure PG store and verify exact seq + wake state parity!
	pgOnly, err := OpenStoreWithOptions(t.TempDir(), StoreOptions{
		Backend:     "postgres",
		PostgresDSN: dsn,
	})
	if err != nil {
		t.Fatalf("OpenStoreWithOptions(postgres): %v", err)
	}
	defer pgOnly.Close()

	sqEvents, err := dual.RecentChannelEvents("qq:group:200", 10)
	if err != nil {
		t.Fatalf("sqlite RecentChannelEvents: %v", err)
	}
	pgEvents, err := pgOnly.RecentChannelEvents("qq:group:200", 10)
	if err != nil {
		t.Fatalf("pg RecentChannelEvents: %v", err)
	}
	if len(sqEvents) != 3 || len(pgEvents) != 3 {
		t.Fatalf("event count mismatch: sqlite=%d pg=%d", len(sqEvents), len(pgEvents))
	}
	for i := range sqEvents {
		if sqEvents[i].Seq != pgEvents[i].Seq || sqEvents[i].ID != pgEvents[i].ID {
			t.Fatalf("seq/id drift at %d: sqlite=(%d,%s) pg=(%d,%s)", i, sqEvents[i].Seq, sqEvents[i].ID, pgEvents[i].Seq, pgEvents[i].ID)
		}
	}
	// Claimed wake must also be fired on PG (not left pending).
	pgPending, err := pgOnly.ListPendingWakes()
	if err != nil || len(pgPending) != 0 {
		t.Fatalf("expected 0 pending wakes on PG after dual claim, got %+v err=%v", pgPending, err)
	}

	// Dual audit writes must appear on PG too.
	if err := dual.AppendAuditToolCall(AuditToolCall{
		TraceID:       "dual-trace",
		RootTraceID:   "dual-trace",
		ToolName:      "bash",
		ResolvedTool:  "bash",
		ArgumentsJSON: `{"command":"pwd"}`,
		OutputText:    "/home",
		OutputBytes:   5,
		Status:        "ok",
		StartedAt:     now,
	}); err != nil {
		t.Fatalf("dual AppendAuditToolCall: %v", err)
	}
	pgCalls, err := pgOnly.QueryAuditToolCalls(AuditToolCallFilter{TraceID: "dual-trace", Limit: 5})
	if err != nil || len(pgCalls) != 1 {
		t.Fatalf("expected 1 dual-written audit tool call on PG, got %d err=%v", len(pgCalls), err)
	}
}
