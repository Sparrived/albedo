package main

import (
	"testing"
	"time"
)

func TestParseSinceFlag(t *testing.T) {
	loc := time.FixedZone("CST", 8*3600)

	if ts, err := parseSinceFlag("", loc); err != nil || !ts.IsZero() {
		t.Fatalf("empty since: got %v err=%v", ts, err)
	}
	if ts, err := parseSinceFlag("24h", loc); err != nil || time.Since(ts) < 23*time.Hour || time.Since(ts) > 25*time.Hour {
		t.Fatalf("24h since unexpected: %v err=%v", ts, err)
	}
	if ts, err := parseSinceFlag("7d", loc); err != nil || time.Since(ts) < 6*24*time.Hour || time.Since(ts) > 8*24*time.Hour {
		t.Fatalf("7d since unexpected: %v err=%v", ts, err)
	}
	if ts, err := parseSinceFlag("2026-12-24", loc); err != nil || ts.In(loc).Format("2006-01-02") != "2026-12-24" {
		t.Fatalf("date since unexpected: %v err=%v", ts, err)
	}
	if _, err := parseSinceFlag("not-a-time", loc); err == nil {
		t.Fatal("expected error for invalid since string")
	}
}
