package meme

import (
	"context"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/memory"
)

func resetPGMemeTables(t *testing.T, hist *memory.Store) {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	_, err := hist.PGPool().Exec(ctx, `
		TRUNCATE TABLE events, meme_jargons, meme_cursors, meme_inference_logs RESTART IDENTITY
	`)
	if err != nil {
		t.Fatalf("truncate meme pg tables: %v", err)
	}
}

func TestPGAndDualMemeStoreParity(t *testing.T) {
	dsn := strings.TrimSpace(os.Getenv("ALBEDO_TEST_PG_DSN"))
	if dsn == "" {
		t.Skip("set ALBEDO_TEST_PG_DSN (pointing to a disposable test database) to run PG meme integration tests")
	}

	dir := t.TempDir()
	hist, err := memory.OpenStoreWithOptions(dir, memory.StoreOptions{
		Backend:     "dual",
		ReadBackend: "sqlite",
		PostgresDSN: dsn,
	})
	if err != nil {
		t.Fatalf("OpenStoreWithOptions(dual): %v", err)
	}
	defer hist.Close()

	cfg := config.Default()
	cfg.DataDir = dir
	eng, err := NewEngine(cfg, nil, hist, nil)
	if err != nil {
		t.Fatalf("NewEngine(dual): %v", err)
	}
	resetPGMemeTables(t, hist)

	now := time.Date(2026, 12, 24, 14, 0, 0, 0, time.UTC)

	// Cursor monotonic GREATEST test.
	if err := eng.Store().SetCursor("qq:group:1", LearnerJargon, 120, now); err != nil {
		t.Fatalf("SetCursor 120: %v", err)
	}
	if err := eng.Store().SetCursor("qq:group:1", LearnerJargon, 80, now.Add(time.Minute)); err != nil {
		t.Fatalf("SetCursor 80: %v", err)
	}

	// Sighting + inference + pin + case-insensitive disable/list.
	j1, err := eng.Store().RecordJargonSighting("大药", 101, now)
	if err != nil || j1.ID <= 0 {
		t.Fatalf("RecordJargonSighting #1: %+v err=%v", j1, err)
	}
	j1b, err := eng.Store().RecordJargonSighting("大药", 105, now.Add(time.Second))
	if err != nil || j1b.SeenCount != 2 || len(j1b.EvidenceSeqs) != 2 {
		t.Fatalf("RecordJargonSighting #2: %+v err=%v", j1b, err)
	}
	if err := eng.Store().UpdateJargonInference(j1.ID, JargonActive, "重磅更新猛料", "吃瓜起哄", 2, now.Add(2*time.Second)); err != nil {
		t.Fatalf("UpdateJargonInference: %v", err)
	}
	if err := eng.Store().AppendInferenceLog(InferenceLog{
		JargonID:     j1.ID,
		Term:         "大药",
		WithCtxJSON:  `{"ok":true}`,
		ResultStatus: JargonActive,
		CreatedAt:    now,
	}); err != nil {
		t.Fatalf("AppendInferenceLog: %v", err)
	}
	pinned, err := eng.Store().PinJargon("GGWP", "打得不错", "游戏结算", MatchAuto, now)
	if err != nil || pinned.Status != JargonPinned {
		t.Fatalf("PinJargon: %+v err=%v", pinned, err)
	}

	// Verify pure PG backend matches SQLite state completely.
	pgHist, err := memory.OpenStoreWithOptions(t.TempDir(), memory.StoreOptions{
		Backend:     "postgres",
		PostgresDSN: dsn,
	})
	if err != nil {
		t.Fatalf("OpenStoreWithOptions(postgres): %v", err)
	}
	defer pgHist.Close()

	pgEng, err := NewEngine(cfg, nil, pgHist, nil)
	if err != nil {
		t.Fatalf("NewEngine(postgres): %v", err)
	}

	seq, _, err := pgEng.Store().GetCursor("qq:group:1", LearnerJargon)
	if err != nil || seq != 120 {
		t.Fatalf("PG GetCursor: got %d want 120 err=%v", seq, err)
	}
	pgJ1, err := pgEng.Store().GetJargonByID(j1.ID)
	if err != nil || pgJ1.Status != JargonActive || pgJ1.SeenCount != 2 || pgJ1.Meaning != "重磅更新猛料" {
		t.Fatalf("PG GetJargonByID: %+v err=%v", pgJ1, err)
	}
	// Case-insensitive ILIKE search on PG.
	listed, err := pgEng.Store().ListJargons("", "ggwp", 10)
	if err != nil || len(listed) != 1 || listed[0].Term != "GGWP" {
		t.Fatalf("PG ListJargons case-insensitive: %+v err=%v", listed, err)
	}
	if n, err := pgEng.Store().DisableByQuery("ggwp"); err != nil || n != 1 {
		t.Fatalf("PG DisableByQuery: n=%d err=%v", n, err)
	}
	logs, err := pgEng.Store().GetInferenceLogs(j1.ID, 5)
	if err != nil || len(logs) != 1 || logs[0].Term != "大药" {
		t.Fatalf("PG GetInferenceLogs: %+v err=%v", logs, err)
	}
	stats, err := pgEng.Store().Stats()
	if err != nil || stats.JargonTotal != 2 || stats.JargonActive != 1 || stats.JargonDisabled != 1 {
		t.Fatalf("PG Stats: %+v err=%v", stats, err)
	}
}
