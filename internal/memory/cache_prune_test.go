package memory

import (
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestPruneDirByAgeAndSize(t *testing.T) {
	dir := t.TempDir()
	now := time.Now()

	writeFile := func(name string, size int, age time.Duration) string {
		p := filepath.Join(dir, name)
		if err := os.WriteFile(p, make([]byte, size), 0o644); err != nil {
			t.Fatal(err)
		}
		ts := now.Add(-age)
		if err := os.Chtimes(p, ts, ts); err != nil {
			t.Fatal(err)
		}
		return p
	}

	oldExpired := writeFile("expired.png", 100, 10*24*time.Hour)
	oldQuota := writeFile("old_quota.png", 400, 3*24*time.Hour)
	mid := writeFile("mid.png", 300, 2*24*time.Hour)
	newest := writeFile("newest.png", 300, 1*time.Hour)

	removed, freed := PruneDirByAgeAndSize(dir, 7*24*time.Hour, 650)
	if removed != 2 || freed != 500 {
		t.Fatalf("expected 2 files / 500 bytes removed, got removed=%d freed=%d", removed, freed)
	}
	if _, err := os.Stat(oldExpired); !os.IsNotExist(err) {
		t.Fatalf("expected expired file removed")
	}
	if _, err := os.Stat(oldQuota); !os.IsNotExist(err) {
		t.Fatalf("expected oldest quota-exceeding file removed")
	}
	if _, err := os.Stat(mid); err != nil {
		t.Fatalf("expected mid file kept: %v", err)
	}
	if _, err := os.Stat(newest); err != nil {
		t.Fatalf("expected newest file kept: %v", err)
	}
}
