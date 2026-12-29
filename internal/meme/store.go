package meme

import (
	"database/sql"
	"fmt"
	"log/slog"
	"sync"
	"time"

	"github.com/Sparrived/albedo/internal/memory"
)

type memeBackend interface {
	loadAllJargons() ([]Jargon, error)
	getCursor(channel, learner string) (int64, time.Time, error)
	setCursor(channel, learner string, lastSeq int64, runAt time.Time) error
	recordJargonSighting(term string, evidenceSeq int64, now time.Time) (Jargon, error)
	updateJargonInference(id int64, status, meaning, vibe string, inferredCount int, now time.Time) error
	pinJargon(term, meaning, vibe, matchMode string, now time.Time) (Jargon, error)
	getJargonByNorm(norm string) (Jargon, error)
	getJargonByID(id int64) (Jargon, error)
	setJargonStatus(id int64, status string) (bool, error)
	disableByQuery(query string) (int, error)
	listJargons(status, query string, limit int) ([]Jargon, error)
	appendInferenceLog(entry InferenceLog) error
	getInferenceLogs(jargonID int64, limit int) ([]InferenceLog, error)
	pruneStaleCandidates(olderThan time.Time, maxSeen int) (int64, error)
	stats() (Stats, error)
}

type syncCapableMemeBackend interface {
	memeBackend
	syncJargon(j Jargon) error
}

// Store persists unified global jargons, per-channel learning cursors, and inference audit logs
// across SQLite, PostgreSQL, or dual-write backends, backed by an in-memory read cache.
type Store struct {
	backend memeBackend

	cacheMu    sync.RWMutex
	cacheValid bool
	jargons    []Jargon
}

// NewStore initializes meme jargon tables on a SQLite *sql.DB and returns a Store.
func NewStore(db *sql.DB) (*Store, error) {
	b, err := newSQLiteMemeBackend(db)
	if err != nil {
		return nil, err
	}
	return &Store{backend: b}, nil
}

// NewStoreFromMemory initializes a meme Store aligned with the configured memory.Store backend(s).
func NewStoreFromMemory(hist *memory.Store, logger *slog.Logger) (*Store, error) {
	if hist == nil {
		return nil, fmt.Errorf("meme store requires non-nil memory store")
	}
	mode := hist.Backend()
	readPG := hist.ReadBackend() == "postgres"
	switch mode {
	case "sqlite":
		b, err := newSQLiteMemeBackend(hist.DB())
		if err != nil {
			return nil, err
		}
		return &Store{backend: b}, nil
	case "postgres":
		b, err := newPGMemeBackend(hist.PGPool(), hist.QueryTimeout())
		if err != nil {
			return nil, err
		}
		return &Store{backend: b}, nil
	case "dual":
		sq, err := newSQLiteMemeBackend(hist.DB())
		if err != nil {
			return nil, err
		}
		pg, err := newPGMemeBackend(hist.PGPool(), hist.QueryTimeout())
		if err != nil {
			return nil, err
		}
		return &Store{backend: newDualMemeBackend(sq, pg, readPG, logger)}, nil
	default:
		return nil, fmt.Errorf("unsupported meme storage backend %q", mode)
	}
}

func (s *Store) invalidateCache() {
	s.cacheMu.Lock()
	s.cacheValid = false
	s.cacheMu.Unlock()
}

func (s *Store) ensureCacheLocked() error {
	if s.cacheValid {
		return nil
	}
	jargons, err := s.backend.loadAllJargons()
	if err != nil {
		return err
	}
	s.jargons = jargons
	s.cacheValid = true
	return nil
}

// Snapshot returns a copy of all cached jargons for zero-DB-hit turn matching.
func (s *Store) Snapshot() ([]Jargon, error) {
	s.cacheMu.RLock()
	if s.cacheValid {
		j := append([]Jargon(nil), s.jargons...)
		s.cacheMu.RUnlock()
		return j, nil
	}
	s.cacheMu.RUnlock()

	s.cacheMu.Lock()
	defer s.cacheMu.Unlock()
	if err := s.ensureCacheLocked(); err != nil {
		return nil, err
	}
	return append([]Jargon(nil), s.jargons...), nil
}

// GetCursor returns last_seq and last_run_at for (channel, learner).
func (s *Store) GetCursor(channel, learner string) (int64, time.Time, error) {
	return s.backend.getCursor(channel, learner)
}

// SetCursor updates last_seq and last_run_at for (channel, learner).
func (s *Store) SetCursor(channel, learner string, lastSeq int64, runAt time.Time) error {
	return s.backend.setCursor(channel, learner, lastSeq, runAt)
}

// RecordJargonSighting increments seen_count and appends evidenceSeq for a term in the unified pool.
// Disabled terms are ignored and never reactivated by learning.
func (s *Store) RecordJargonSighting(term string, evidenceSeq int64, now time.Time) (Jargon, error) {
	j, err := s.backend.recordJargonSighting(term, evidenceSeq, now)
	if err == nil && j.Status != JargonDisabled {
		s.invalidateCache()
	}
	return j, err
}

func mergeEvidenceSeqs(existing []int64, add int64) []int64 {
	seen := make(map[int64]bool, len(existing)+1)
	var all []int64
	for _, s := range existing {
		if s > 0 && !seen[s] {
			seen[s] = true
			all = append(all, s)
		}
	}
	if add > 0 && !seen[add] {
		all = append(all, add)
	}
	// Keep up to 32 entries: earliest 8 + latest 24 so historical origin and recent usage both survive.
	if len(all) <= 32 {
		return all
	}
	head := append([]int64(nil), all[:8]...)
	tail := all[len(all)-24:]
	return append(head, tail...)
}

// UpdateJargonInference writes the 3-stage inference outcome back.
// Never overwrites pinned or disabled entries; rejected outcomes preserve any previous meaning.
func (s *Store) UpdateJargonInference(id int64, status, meaning, vibe string, inferredCount int, now time.Time) error {
	err := s.backend.updateJargonInference(id, status, meaning, vibe, inferredCount, now)
	if err == nil {
		s.invalidateCache()
	}
	return err
}

// PinJargon inserts or updates a master-taught jargon entry and marks it pinned.
func (s *Store) PinJargon(term, meaning, vibe, matchMode string, now time.Time) (Jargon, error) {
	j, err := s.backend.pinJargon(term, meaning, vibe, matchMode, now)
	if err == nil {
		s.invalidateCache()
	}
	return j, err
}

// GetJargonByNorm looks up one jargon by normalized term.
func (s *Store) GetJargonByNorm(norm string) (Jargon, error) {
	return s.backend.getJargonByNorm(norm)
}

// GetJargonByID fetches one jargon by primary key.
func (s *Store) GetJargonByID(id int64) (Jargon, error) {
	return s.backend.getJargonByID(id)
}

// SetJargonStatus updates the status of a jargon by ID.
func (s *Store) SetJargonStatus(id int64, status string) (bool, error) {
	ok, err := s.backend.setJargonStatus(id, status)
	if err == nil && ok {
		s.invalidateCache()
	}
	return ok, err
}

// DisableByQuery disables matching jargon items containing query (case-insensitive).
func (s *Store) DisableByQuery(query string) (int, error) {
	n, err := s.backend.disableByQuery(query)
	if err == nil && n > 0 {
		s.invalidateCache()
	}
	return n, err
}

// ListJargons queries jargons optionally filtered by status and keyword, ordered by seen_count desc.
func (s *Store) ListJargons(status, query string, limit int) ([]Jargon, error) {
	return s.backend.listJargons(status, query, limit)
}

// AppendInferenceLog stores one 3-stage inference trace and trims logs beyond the newest 200 entries.
func (s *Store) AppendInferenceLog(entry InferenceLog) error {
	return s.backend.appendInferenceLog(entry)
}

// GetInferenceLogs returns recent inference logs for a jargon ID.
func (s *Store) GetInferenceLogs(jargonID int64, limit int) ([]InferenceLog, error) {
	return s.backend.getInferenceLogs(jargonID, limit)
}

// PruneStaleCandidates deletes stale low-count candidate jargons older than olderThan.
func (s *Store) PruneStaleCandidates(olderThan time.Time, maxSeen int) (int64, error) {
	n, err := s.backend.pruneStaleCandidates(olderThan, maxSeen)
	if err == nil && n > 0 {
		s.invalidateCache()
	}
	return n, err
}

// Stats returns counts grouped by status across jargons.
func (s *Store) Stats() (Stats, error) {
	return s.backend.stats()
}
