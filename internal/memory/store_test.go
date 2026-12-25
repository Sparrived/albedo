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

func TestPortraitAliasesAndResolution(t *testing.T) {
	dir := t.TempDir()
	ws, err := NewWorkspace(dir, filepath.Join(dir, "home"))
	if err != nil {
		t.Fatal(err)
	}
	for _, char := range []string{"遇健_女版", "遇健", "卡咔", "Yuki", "临雀"} {
		pdir := filepath.Join(dir, "assets", "portraits", char)
		if err := os.MkdirAll(pdir, 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(pdir, "01.png"), []byte("\x89PNG\r\n\x1a\nfake"), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	aliasYAML := `aliases:
  遇健_女版: ["轩宝", "2364852749"]
  卡咔: ["狐", "狐狐"]
  Yuki: ["雪宝", "ki酱"]
`
	if err := os.WriteFile(filepath.Join(dir, "assets", "portraits", "aliases.yaml"), []byte(aliasYAML), 0o644); err != nil {
		t.Fatal(err)
	}

	cases := []struct {
		query    string
		want     string
		wantVia  bool
	}{
		{"轩宝", "遇健_女版", true},
		{"2364852749", "遇健_女版", true},
		{"遇健", "遇健", false},
		{"遇健女版", "遇健_女版", true},
		{"狐狐", "卡咔", true},
		{"BOT yuki（池宇健开发）", "Yuki", true},
		{"雪宝", "Yuki", true},
	}
	for _, tc := range cases {
		canon, paths, via, ok := ws.ResolvePortrait(tc.query)
		if !ok || canon != tc.want || via != tc.wantVia || len(paths) != 1 {
			t.Fatalf("ResolvePortrait(%q) = (%q, %d paths, via=%v, ok=%v), want (%q, via=%v, ok=true)",
				tc.query, canon, len(paths), via, ok, tc.want, tc.wantVia)
		}
	}

	idx := ws.FormatPortraitIndex()
	if !strings.Contains(idx, "遇健_女版(轩宝)") || !strings.Contains(idx, "卡咔(狐/狐狐)") || strings.Contains(idx, "2364852749") {
		t.Fatalf("unexpected FormatPortraitIndex: %q", idx)
	}

	if err := ws.SavePortraitAlias("雀雀", "临雀"); err != nil {
		t.Fatalf("SavePortraitAlias failed: %v", err)
	}
	canon, _, via, ok := ws.ResolvePortrait("雀雀")
	if !ok || canon != "临雀" || !via {
		t.Fatalf("expected saved alias 雀雀->临雀, got (%q, via=%v, ok=%v)", canon, via, ok)
	}
}
