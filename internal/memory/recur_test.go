package memory

import (
	"database/sql"
	"path/filepath"
	"testing"
	"time"
)

func TestRecurRuleDailyAndCron(t *testing.T) {
	sh := time.FixedZone("CST", 8*3600)

	// Mid-day slot -> next even hour.
	base := time.Date(2026, 12, 26, 15, 20, 0, 0, sh)
	next, err := NextOccurrence("daily@08:00,10:00,12:00,14:00,16:00,18:00", base, sh)
	if err != nil {
		t.Fatalf("daily@ next: %v", err)
	}
	want := time.Date(2026, 12, 26, 16, 0, 0, 0, sh).UTC()
	if !next.Equal(want) {
		t.Fatalf("got %v, want %v", next.In(sh), want.In(sh))
	}

	// Exact 18:00 boundary -> rolls over to tomorrow 08:00.
	at18 := time.Date(2026, 12, 26, 18, 0, 0, 0, sh)
	next2, err := NextOccurrence("daily@18:00,08:00,10:00,12:00,14:00,16:00", at18, sh)
	if err != nil {
		t.Fatalf("daily@ rollover: %v", err)
	}
	want2 := time.Date(2026, 12, 27, 8, 0, 0, 0, sh).UTC()
	if !next2.Equal(want2) {
		t.Fatalf("got %v, want %v", next2.In(sh), want2.In(sh))
	}

	// Equivalent 5-field cron: 0 8-18/2 * * *
	cronNext, err := NextOccurrence("0 8-18/2 * * *", at18, sh)
	if err != nil {
		t.Fatalf("cron next: %v", err)
	}
	if !cronNext.Equal(want2) {
		t.Fatalf("cron got %v, want %v", cronNext.In(sh), want2.In(sh))
	}

	// Weekday-only cron: Sat Dec 26 2026 -> Mon Dec 28 2026 08:30
	wkNext, err := NextOccurrence("30 8 * * 1-5", base, sh)
	if err != nil {
		t.Fatalf("weekday cron: %v", err)
	}
	wantMon := time.Date(2026, 12, 28, 8, 30, 0, 0, sh).UTC()
	if !wkNext.Equal(wantMon) {
		t.Fatalf("weekday got %v, want %v", wkNext.In(sh), wantMon.In(sh))
	}

	// every:2h
	evNext, err := NextOccurrence("every:2h", base, sh)
	if err != nil {
		t.Fatalf("every:2h: %v", err)
	}
	if !evNext.Equal(base.Add(2 * time.Hour).UTC()) {
		t.Fatalf("every got %v", evNext)
	}

	// MinRecurGap check
	gap, err := MinRecurGap("daily@08:00,10:00,12:00,14:00,16:00,18:00", base, sh)
	if err != nil || gap != 2*time.Hour {
		t.Fatalf("expected 2h min gap, got %v (err=%v)", gap, err)
	}
	tooFast, err := MinRecurGap("*/5 * * * *", base, sh)
	if err != nil || tooFast != 5*time.Minute {
		t.Fatalf("expected 5m min gap, got %v (err=%v)", tooFast, err)
	}

	for _, bad := range []string{"", "daily@", "daily@25:00", "every:30s", "0 0 * *", "99 * * * *"} {
		if err := ValidateRecurRule(bad); err == nil {
			t.Fatalf("expected invalid rule %q to fail", bad)
		}
	}
}

func TestSQLiteRecurringWakeClaimAndMigration(t *testing.T) {
	dir := t.TempDir()
	sh := time.FixedZone("CST", 8*3600)

	// 1. Seed a legacy SQLite DB missing recur_rule/exec_cmd/exec_mode columns.
	dbPath := filepath.Join(dir, "state.db")
	rawDB, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	_, err = rawDB.Exec(`CREATE TABLE wakes (
		id TEXT PRIMARY KEY,
		due_at TEXT NOT NULL,
		channel TEXT NOT NULL DEFAULT '',
		note TEXT NOT NULL,
		status TEXT NOT NULL DEFAULT 'pending',
		created_at TEXT NOT NULL,
		fired_at TEXT NOT NULL DEFAULT ''
	)`)
	if err != nil {
		t.Fatal(err)
	}
	_ = rawDB.Close()

	// 2. OpenStoreWithOptions must cleanly migrate legacy wakes table.
	store, err := OpenStoreWithOptions(dir, StoreOptions{Backend: "sqlite", Location: sh})
	if err != nil {
		t.Fatalf("open migrated store: %v", err)
	}
	defer store.Close()

	due16 := time.Date(2026, 12, 26, 16, 0, 0, 0, sh).UTC()
	if err := store.ScheduleWake(Wake{
		ID:        "wake-rec",
		DueAt:     due16,
		Channel:   "qq:group:1057020972",
		Note:      "腾讯科技新闻播报",
		RecurRule: "daily@08:00,10:00,12:00,14:00,16:00,18:00",
		ExecCmd:   "albedo fetch qqnews -channel tech -limit 12",
		ExecMode:  "direct_card",
		CreatedAt: due16.Add(-time.Hour),
	}); err != nil {
		t.Fatalf("schedule recurring wake: %v", err)
	}
	if err := store.ScheduleWake(Wake{
		ID:        "wake-once",
		DueAt:     due16,
		Channel:   "internal",
		Note:      "一次性提醒",
		CreatedAt: due16.Add(-time.Hour),
	}); err != nil {
		t.Fatalf("schedule one-shot wake: %v", err)
	}

	// Claim at 16:00:02 -> recurring wake stays pending & advances to 18:00; one-shot fires.
	claimAt := due16.Add(2 * time.Second)
	due, err := store.ClaimDueWakes(claimAt)
	if err != nil {
		t.Fatalf("ClaimDueWakes: %v", err)
	}
	if len(due) != 2 {
		t.Fatalf("expected 2 due wakes, got %d", len(due))
	}

	var recClaimed Wake
	for _, w := range due {
		if w.ID == "wake-rec" {
			recClaimed = w
		}
	}
	want18 := time.Date(2026, 12, 26, 18, 0, 0, 0, sh).UTC()
	if !recClaimed.DueAt.Equal(due16) {
		t.Fatalf("claimed DueAt should be original slot %v, got %v", due16, recClaimed.DueAt)
	}
	if !recClaimed.NextDueAt.Equal(want18) {
		t.Fatalf("expected NextDueAt=%v, got %v", want18, recClaimed.NextDueAt)
	}
	if recClaimed.ExecCmd != "albedo fetch qqnews -channel tech -limit 12" || recClaimed.ExecMode != "direct_card" {
		t.Fatalf("exec fields lost: %+v", recClaimed)
	}

	pending, err := store.ListPendingWakes()
	if err != nil {
		t.Fatalf("ListPendingWakes: %v", err)
	}
	if len(pending) != 1 || pending[0].ID != "wake-rec" || !pending[0].DueAt.Equal(want18) {
		t.Fatalf("unexpected pending wakes after claim: %+v", pending)
	}
}
