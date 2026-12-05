package meme

import (
	"database/sql"
	"encoding/json"
	"fmt"
	"strings"
	"sync"
	"time"
)

// Store persists unified global jargons, per-channel learning cursors, and inference audit logs
// inside Albedo's shared SQLite database, backed by an in-memory read cache.
type Store struct {
	db *sql.DB

	cacheMu    sync.RWMutex
	cacheValid bool
	jargons    []Jargon
}

// NewStore initializes meme jargon tables on db and returns a Store.
func NewStore(db *sql.DB) (*Store, error) {
	if db == nil {
		return nil, fmt.Errorf("meme store requires non-nil db")
	}
	schema := `
CREATE TABLE IF NOT EXISTS meme_jargons (
	id                  INTEGER PRIMARY KEY AUTOINCREMENT,
	term                TEXT NOT NULL,
	term_norm           TEXT NOT NULL UNIQUE,
	match_mode          TEXT NOT NULL DEFAULT 'auto',
	meaning             TEXT NOT NULL DEFAULT '',
	vibe                TEXT NOT NULL DEFAULT '',
	status              TEXT NOT NULL DEFAULT 'candidate',
	seen_count          INTEGER NOT NULL DEFAULT 1,
	last_inferred_count INTEGER NOT NULL DEFAULT 0,
	evidence_seqs       TEXT NOT NULL DEFAULT '[]',
	created_by          TEXT NOT NULL DEFAULT 'ai',
	last_seen_at        TEXT NOT NULL,
	updated_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_meme_jargons_status ON meme_jargons(status);

CREATE TABLE IF NOT EXISTS meme_cursors (
	channel     TEXT NOT NULL,
	learner     TEXT NOT NULL,
	last_seq    INTEGER NOT NULL DEFAULT 0,
	last_run_at TEXT NOT NULL DEFAULT '',
	PRIMARY KEY (channel, learner)
);

CREATE TABLE IF NOT EXISTS meme_inference_logs (
	id            INTEGER PRIMARY KEY AUTOINCREMENT,
	jargon_id     INTEGER NOT NULL,
	term          TEXT NOT NULL,
	with_ctx_json TEXT NOT NULL DEFAULT '',
	only_json     TEXT NOT NULL DEFAULT '',
	compare_json  TEXT NOT NULL DEFAULT '',
	result_status TEXT NOT NULL DEFAULT '',
	created_at    TEXT NOT NULL
);
`
	if _, err := db.Exec(schema); err != nil {
		return nil, fmt.Errorf("init meme schema: %w", err)
	}
	return &Store{db: db}, nil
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
	jargons, err := s.loadAllJargons()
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

func (s *Store) loadAllJargons() ([]Jargon, error) {
	rows, err := s.db.Query(
		`SELECT id, term, term_norm, match_mode, meaning, vibe, status, seen_count, last_inferred_count, evidence_seqs, created_by, last_seen_at, updated_at
		 FROM meme_jargons ORDER BY id ASC`,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return scanJargons(rows)
}

func scanJargons(rows *sql.Rows) ([]Jargon, error) {
	var out []Jargon
	for rows.Next() {
		var j Jargon
		var evJSON, lastSeen, updated string
		if err := rows.Scan(
			&j.ID, &j.Term, &j.TermNorm, &j.MatchMode, &j.Meaning, &j.Vibe,
			&j.Status, &j.SeenCount, &j.LastInferredCount, &evJSON, &j.CreatedBy, &lastSeen, &updated,
		); err != nil {
			return nil, err
		}
		_ = json.Unmarshal([]byte(evJSON), &j.EvidenceSeqs)
		j.LastSeenAt, _ = time.Parse(time.RFC3339Nano, lastSeen)
		j.UpdatedAt, _ = time.Parse(time.RFC3339Nano, updated)
		out = append(out, j)
	}
	return out, rows.Err()
}

// GetCursor returns last_seq and last_run_at for (channel, learner).
func (s *Store) GetCursor(channel, learner string) (int64, time.Time, error) {
	var seq int64
	var runStr string
	err := s.db.QueryRow(
		`SELECT last_seq, last_run_at FROM meme_cursors WHERE channel = ? AND learner = ?`,
		channel, learner,
	).Scan(&seq, &runStr)
	if err == sql.ErrNoRows {
		return 0, time.Time{}, nil
	}
	if err != nil {
		return 0, time.Time{}, err
	}
	var runAt time.Time
	if runStr != "" {
		runAt, _ = time.Parse(time.RFC3339Nano, runStr)
	}
	return seq, runAt, nil
}

// SetCursor updates last_seq and last_run_at for (channel, learner).
func (s *Store) SetCursor(channel, learner string, lastSeq int64, runAt time.Time) error {
	_, err := s.db.Exec(
		`INSERT INTO meme_cursors (channel, learner, last_seq, last_run_at) VALUES (?, ?, ?, ?)
		 ON CONFLICT(channel, learner) DO UPDATE SET
		   last_seq = MAX(meme_cursors.last_seq, excluded.last_seq),
		   last_run_at = excluded.last_run_at`,
		channel, learner, lastSeq, runAt.UTC().Format(time.RFC3339Nano),
	)
	return err
}

// RecordJargonSighting increments seen_count and appends evidenceSeq for a term in the unified pool.
// Disabled terms are ignored and never reactivated by learning.
func (s *Store) RecordJargonSighting(term string, evidenceSeq int64, now time.Time) (Jargon, error) {
	term = strings.TrimSpace(term)
	norm := NormalizeTerm(term)
	if norm == "" {
		return Jargon{}, fmt.Errorf("empty term")
	}
	nowStr := now.UTC().Format(time.RFC3339Nano)

	var cur Jargon
	var evJSON, lastSeen, updated string
	err := s.db.QueryRow(
		`SELECT id, term, term_norm, match_mode, meaning, vibe, status, seen_count, last_inferred_count, evidence_seqs, created_by, last_seen_at, updated_at
		 FROM meme_jargons WHERE term_norm = ?`,
		norm,
	).Scan(
		&cur.ID, &cur.Term, &cur.TermNorm, &cur.MatchMode, &cur.Meaning, &cur.Vibe,
		&cur.Status, &cur.SeenCount, &cur.LastInferredCount, &evJSON, &cur.CreatedBy, &lastSeen, &updated,
	)
	if err == sql.ErrNoRows {
		var seqs []int64
		if evidenceSeq > 0 {
			seqs = []int64{evidenceSeq}
		}
		evBytes, _ := json.Marshal(seqs)
		res, ierr := s.db.Exec(
			`INSERT INTO meme_jargons (term, term_norm, match_mode, meaning, vibe, status, seen_count, last_inferred_count, evidence_seqs, created_by, last_seen_at, updated_at)
			 VALUES (?, ?, ?, '', '', ?, 1, 0, ?, 'ai', ?, ?)`,
			term, norm, MatchAuto, JargonCandidate, string(evBytes), nowStr, nowStr,
		)
		if ierr != nil {
			return Jargon{}, ierr
		}
		id, _ := res.LastInsertId()
		s.invalidateCache()
		return Jargon{
			ID:           id,
			Term:         term,
			TermNorm:     norm,
			MatchMode:    MatchAuto,
			Status:       JargonCandidate,
			SeenCount:    1,
			EvidenceSeqs: seqs,
			CreatedBy:    "ai",
			LastSeenAt:   now.UTC(),
			UpdatedAt:    now.UTC(),
		}, nil
	}
	if err != nil {
		return Jargon{}, err
	}
	_ = json.Unmarshal([]byte(evJSON), &cur.EvidenceSeqs)
	cur.LastSeenAt, _ = time.Parse(time.RFC3339Nano, lastSeen)
	cur.UpdatedAt, _ = time.Parse(time.RFC3339Nano, updated)
	if cur.Status == JargonDisabled {
		return cur, nil
	}
	cur.SeenCount++
	cur.EvidenceSeqs = mergeEvidenceSeqs(cur.EvidenceSeqs, evidenceSeq)
	evBytes, _ := json.Marshal(cur.EvidenceSeqs)
	if _, uerr := s.db.Exec(
		`UPDATE meme_jargons SET seen_count = ?, evidence_seqs = ?, last_seen_at = ?, updated_at = ? WHERE id = ?`,
		cur.SeenCount, string(evBytes), nowStr, nowStr, cur.ID,
	); uerr != nil {
		return Jargon{}, uerr
	}
	cur.LastSeenAt = now.UTC()
	cur.UpdatedAt = now.UTC()
	s.invalidateCache()
	return cur, nil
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
	var curStatus, curMeaning, curVibe string
	err := s.db.QueryRow(`SELECT status, meaning, vibe FROM meme_jargons WHERE id = ?`, id).Scan(&curStatus, &curMeaning, &curVibe)
	if err != nil {
		return err
	}
	if curStatus == JargonPinned || curStatus == JargonDisabled {
		return nil
	}
	if status == JargonRejected {
		meaning = curMeaning
		vibe = curVibe
	}
	_, err = s.db.Exec(
		`UPDATE meme_jargons
		 SET status = ?, meaning = ?, vibe = ?, last_inferred_count = ?, updated_at = ?
		 WHERE id = ?`,
		status, meaning, vibe, inferredCount, now.UTC().Format(time.RFC3339Nano), id,
	)
	if err == nil {
		s.invalidateCache()
	}
	return err
}

// PinJargon inserts or updates a master-taught jargon entry and marks it pinned.
func (s *Store) PinJargon(term, meaning, vibe, matchMode string, now time.Time) (Jargon, error) {
	term = strings.TrimSpace(term)
	norm := NormalizeTerm(term)
	if norm == "" || strings.TrimSpace(meaning) == "" {
		return Jargon{}, fmt.Errorf("term and meaning are required")
	}
	if matchMode != MatchExactPunct && matchMode != MatchAuto {
		if hasOnlyCJK(norm) && len([]rune(norm)) == 1 {
			matchMode = MatchExactPunct
		} else {
			matchMode = MatchAuto
		}
	}
	nowStr := now.UTC().Format(time.RFC3339Nano)
	_, err := s.db.Exec(
		`INSERT INTO meme_jargons (term, term_norm, match_mode, meaning, vibe, status, seen_count, last_inferred_count, evidence_seqs, created_by, last_seen_at, updated_at)
		 VALUES (?, ?, ?, ?, ?, ?, 1, 0, '[]', 'master', ?, ?)
		 ON CONFLICT(term_norm) DO UPDATE SET
		   term = excluded.term,
		   match_mode = excluded.match_mode,
		   meaning = excluded.meaning,
		   vibe = excluded.vibe,
		   status = ?,
		   created_by = 'master',
		   updated_at = excluded.updated_at`,
		term, norm, matchMode, strings.TrimSpace(meaning), strings.TrimSpace(vibe), JargonPinned, nowStr, nowStr, JargonPinned,
	)
	if err != nil {
		return Jargon{}, err
	}
	s.invalidateCache()
	return s.GetJargonByNorm(norm)
}

// GetJargonByNorm looks up one jargon by normalized term.
func (s *Store) GetJargonByNorm(norm string) (Jargon, error) {
	rows, err := s.db.Query(
		`SELECT id, term, term_norm, match_mode, meaning, vibe, status, seen_count, last_inferred_count, evidence_seqs, created_by, last_seen_at, updated_at
		 FROM meme_jargons WHERE term_norm = ?`,
		NormalizeTerm(norm),
	)
	if err != nil {
		return Jargon{}, err
	}
	defer rows.Close()
	items, err := scanJargons(rows)
	if err != nil {
		return Jargon{}, err
	}
	if len(items) == 0 {
		return Jargon{}, sql.ErrNoRows
	}
	return items[0], nil
}

// GetJargonByID fetches one jargon by primary key.
func (s *Store) GetJargonByID(id int64) (Jargon, error) {
	rows, err := s.db.Query(
		`SELECT id, term, term_norm, match_mode, meaning, vibe, status, seen_count, last_inferred_count, evidence_seqs, created_by, last_seen_at, updated_at
		 FROM meme_jargons WHERE id = ?`,
		id,
	)
	if err != nil {
		return Jargon{}, err
	}
	defer rows.Close()
	items, err := scanJargons(rows)
	if err != nil {
		return Jargon{}, err
	}
	if len(items) == 0 {
		return Jargon{}, sql.ErrNoRows
	}
	return items[0], nil
}

// SetJargonStatus updates the status of a jargon by ID.
func (s *Store) SetJargonStatus(id int64, status string) (bool, error) {
	res, err := s.db.Exec(
		`UPDATE meme_jargons SET status = ?, updated_at = ? WHERE id = ?`,
		status, time.Now().UTC().Format(time.RFC3339Nano), id,
	)
	if err != nil {
		return false, err
	}
	n, _ := res.RowsAffected()
	if n > 0 {
		s.invalidateCache()
	}
	return n > 0, nil
}

// DisableByQuery disables matching jargon items containing query (case-insensitive).
func (s *Store) DisableByQuery(query string) (int, error) {
	q := strings.TrimSpace(query)
	if q == "" {
		return 0, fmt.Errorf("query is required")
	}
	like := "%" + q + "%"
	nowStr := time.Now().UTC().Format(time.RFC3339Nano)
	res, err := s.db.Exec(
		`UPDATE meme_jargons SET status = ?, updated_at = ? WHERE status != ? AND (term LIKE ? OR term_norm LIKE ? OR meaning LIKE ?)`,
		JargonDisabled, nowStr, JargonDisabled, like, "%"+NormalizeTerm(q)+"%", like,
	)
	if err != nil {
		return 0, err
	}
	n, _ := res.RowsAffected()
	if n > 0 {
		s.invalidateCache()
	}
	return int(n), nil
}

// ListJargons queries jargons optionally filtered by status and keyword, ordered by seen_count desc.
func (s *Store) ListJargons(status, query string, limit int) ([]Jargon, error) {
	if limit <= 0 || limit > 200 {
		limit = 50
	}
	var conds []string
	var args []any
	if strings.TrimSpace(status) != "" {
		conds = append(conds, "status = ?")
		args = append(args, strings.TrimSpace(status))
	}
	if strings.TrimSpace(query) != "" {
		like := "%" + strings.TrimSpace(query) + "%"
		conds = append(conds, "(term LIKE ? OR meaning LIKE ? OR vibe LIKE ?)")
		args = append(args, like, like, like)
	}
	q := `SELECT id, term, term_norm, match_mode, meaning, vibe, status, seen_count, last_inferred_count, evidence_seqs, created_by, last_seen_at, updated_at FROM meme_jargons`
	if len(conds) > 0 {
		q += " WHERE " + strings.Join(conds, " AND ")
	}
	q += " ORDER BY seen_count DESC, id DESC LIMIT ?"
	args = append(args, limit)
	rows, err := s.db.Query(q, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return scanJargons(rows)
}

// AppendInferenceLog stores one 3-stage inference trace and trims logs beyond the newest 200 entries.
func (s *Store) AppendInferenceLog(entry InferenceLog) error {
	if entry.CreatedAt.IsZero() {
		entry.CreatedAt = time.Now().UTC()
	}
	if _, err := s.db.Exec(
		`INSERT INTO meme_inference_logs (jargon_id, term, with_ctx_json, only_json, compare_json, result_status, created_at)
		 VALUES (?, ?, ?, ?, ?, ?, ?)`,
		entry.JargonID, entry.Term, entry.WithCtxJSON, entry.OnlyJSON, entry.CompareJSON,
		entry.ResultStatus, entry.CreatedAt.UTC().Format(time.RFC3339Nano),
	); err != nil {
		return err
	}
	_, _ = s.db.Exec(
		`DELETE FROM meme_inference_logs WHERE id NOT IN (SELECT id FROM meme_inference_logs ORDER BY id DESC LIMIT 200)`,
	)
	return nil
}

// GetInferenceLogs returns recent inference logs for a jargon ID.
func (s *Store) GetInferenceLogs(jargonID int64, limit int) ([]InferenceLog, error) {
	if limit <= 0 {
		limit = 5
	}
	rows, err := s.db.Query(
		`SELECT id, jargon_id, term, with_ctx_json, only_json, compare_json, result_status, created_at
		 FROM meme_inference_logs WHERE jargon_id = ? ORDER BY id DESC LIMIT ?`,
		jargonID, limit,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []InferenceLog
	for rows.Next() {
		var l InferenceLog
		var tsStr string
		if err := rows.Scan(&l.ID, &l.JargonID, &l.Term, &l.WithCtxJSON, &l.OnlyJSON, &l.CompareJSON, &l.ResultStatus, &tsStr); err != nil {
			return nil, err
		}
		l.CreatedAt, _ = time.Parse(time.RFC3339Nano, tsStr)
		out = append(out, l)
	}
	return out, rows.Err()
}

// Stats returns counts grouped by status across jargons.
func (s *Store) Stats() (Stats, error) {
	var st Stats
	rows, err := s.db.Query(`SELECT status, COUNT(*) FROM meme_jargons GROUP BY status`)
	if err != nil {
		return st, err
	}
	defer rows.Close()
	for rows.Next() {
		var status string
		var cnt int
		if err := rows.Scan(&status, &cnt); err != nil {
			return st, err
		}
		st.JargonTotal += cnt
		switch status {
		case JargonActive, JargonSettled:
			st.JargonActive += cnt
		case JargonPinned:
			st.JargonPinned += cnt
		case JargonCandidate:
			st.JargonCandidate += cnt
		case JargonRejected:
			st.JargonRejected += cnt
		case JargonDisabled:
			st.JargonDisabled += cnt
		}
	}
	return st, rows.Err()
}
