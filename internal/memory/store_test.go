package memory

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestWorkspaceConfinementAndNotes(t *testing.T) {
	dir := t.TempDir()
	ws, err := NewWorkspace(dir, filepath.Join(dir, "home"))
	if err != nil {
		t.Fatalf("NewWorkspace: %v", err)
	}

	if err := ws.WriteNote("MEMORY.md", "# 核心记忆\n临雀是我的伙伴", false); err != nil {
		t.Fatalf("WriteNote MEMORY.md: %v", err)
	}
	if err := ws.WriteNote("memory/people/linque.md", "喜欢折腾服务器", false); err != nil {
		t.Fatalf("WriteNote people: %v", err)
	}
	if err := ws.WriteNote("memory/people/linque.md", "住在192.168.2.181", true); err != nil {
		t.Fatalf("Append note: %v", err)
	}

	got, err := ws.ReadNote("memory/people/linque.md")
	if err != nil || !strings.Contains(got, "喜欢折腾服务器") || !strings.Contains(got, "192.168.2.181") {
		t.Fatalf("unexpected note content: %q err=%v", got, err)
	}

	// Must block path escape and SOUL.md overwrites.
	for _, bad := range []string{"SOUL.md", "../outside.md", "config.yaml", "/etc/passwd"} {
		if err := ws.WriteNote(bad, "hack", false); err == nil {
			t.Fatalf("expected error writing forbidden path %q", bad)
		}
	}

	// Sticker variant grouping (开心__1.png + 开心__2.png -> "开心").
	sdir := filepath.Join(dir, "assets", "stickers")
	_ = os.WriteFile(filepath.Join(sdir, "开心__1.png"), []byte("x"), 0o644)
	_ = os.WriteFile(filepath.Join(sdir, "开心__2.png"), []byte("x"), 0o644)
	groups := ws.ListStickers()
	if len(groups) != 1 || len(groups["开心"]) != 2 {
		t.Fatalf("expected 1 sticker group '开心' with 2 variants, got %+v", groups)
	}
	if picked, ok := ws.PickSticker("开心"); !ok || !strings.Contains(picked, "开心__") {
		t.Fatalf("expected PickSticker('开心') to pick a variant, got %q ok=%v", picked, ok)
	}
}

func TestStoreHistoryCJKSearchAndWakes(t *testing.T) {
	store, err := OpenStore(t.TempDir())
	if err != nil {
		t.Fatalf("OpenStore: %v", err)
	}
	defer store.Close()

	now := time.Now().UTC()
	_ = store.AppendEvent(HistoryEntry{
		ID:        "e1",
		Source:    "qq",
		Channel:   "qq:private:123",
		Role:      "user",
		ActorID:   "123",
		ActorName: "临雀",
		Kind:      "message",
		Content:   "我昨晚给月白换了个全新的Go底层架构",
		Timestamp: now.Add(-time.Minute),
	})
	// Duplicate ID must be ignored idempotently.
	_ = store.AppendEvent(HistoryEntry{
		ID:        "e1",
		Source:    "qq",
		Channel:   "qq:private:123",
		Role:      "user",
		ActorID:   "123",
		ActorName: "临雀",
		Kind:      "message",
		Content:   "duplicate",
		Timestamp: now,
	})

	recent, err := store.RecentChannelEvents("qq:private:123", 10)
	if err != nil || len(recent) != 1 {
		t.Fatalf("expected 1 deduplicated event, got %d err=%v", len(recent), err)
	}

	hits, err := store.SearchHistory("底层架构", "", 10)
	if err != nil || len(hits) != 1 {
		t.Fatalf("expected CJK search hit, got %d err=%v", len(hits), err)
	}

	// Schedule one due wake and one future wake.
	_ = store.ScheduleWake(Wake{ID: "w1", DueAt: now.Add(-time.Second), Channel: "internal", Note: "检查脚本结果", CreatedAt: now})
	_ = store.ScheduleWake(Wake{ID: "w2", DueAt: now.Add(time.Hour), Channel: "internal", Note: "明天再看", CreatedAt: now})

	claimed, err := store.ClaimDueWakes(now)
	if err != nil || len(claimed) != 1 || claimed[0].ID != "w1" {
		t.Fatalf("expected w1 claimed, got %+v err=%v", claimed, err)
	}
	// Second claim must return empty.
	again, _ := store.ClaimDueWakes(now)
	if len(again) != 0 {
		t.Fatalf("expected 0 on second claim, got %d", len(again))
	}
	if ok, _ := store.CancelWake("w2"); !ok {
		t.Fatal("expected w2 cancel to succeed")
	}
}

func TestLastActivityTimeIgnoresBystanderGroupMessages(t *testing.T) {
	store, err := OpenStore(t.TempDir())
	if err != nil {
		t.Fatalf("OpenStore: %v", err)
	}
	defer store.Close()

	base := time.Date(2026, 11, 28, 12, 0, 0, 0, time.UTC)
	if err := store.AppendEvent(HistoryEntry{
		ID: "a1", Source: "qq", Channel: "qq:group:1", Role: "assistant", ActorID: "self", Content: "hi", Timestamp: base,
	}); err != nil {
		t.Fatal(err)
	}
	// Bystander user message 2 hours later must not reset the being's own idle timer.
	if err := store.AppendEvent(HistoryEntry{
		ID: "u1", Source: "qq", Channel: "qq:group:1", Role: "user", ActorID: "999", Content: "random chat", Timestamp: base.Add(2 * time.Hour),
	}); err != nil {
		t.Fatal(err)
	}
	got, err := store.LastActivityTime()
	if err != nil {
		t.Fatalf("LastActivityTime: %v", err)
	}
	if !got.Equal(base) {
		t.Fatalf("expected assistant activity %v, got %v", base, got)
	}

	// Self-wake event advances LastActivityTime even if the being stays silent.
	wakeTime := base.Add(3 * time.Hour)
	if err := store.AppendEvent(HistoryEntry{
		ID: "w1", Source: "wake", Channel: "internal", Role: "event", ActorID: "self", Kind: "wake_due", Content: "wander", Timestamp: wakeTime,
	}); err != nil {
		t.Fatal(err)
	}
	got, err = store.LastActivityTime()
	if err != nil {
		t.Fatalf("LastActivityTime after wake: %v", err)
	}
	if !got.Equal(wakeTime) {
		t.Fatalf("expected wake activity %v, got %v", wakeTime, got)
	}
}
