package meme

import (
	"database/sql"
	"encoding/json"
	"fmt"
	"strings"
	"sync"
	"time"
)

// Store persists unified global jargons, expressions, per-channel learning cursors,
// and inference audit logs inside Albedo's shared SQLite database, backed by an in-memory read cache.
type Store struct {
	db *sql.DB

	cacheMu    sync.RWMutex
	cacheValid bool
	jargons    []Jargon
	exprs      []Expression
}

// NewStore initializes meme tables on db and returns a Store.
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

CREATE TABLE IF NOT EXISTS meme_expressions (
	id            INTEGER PRIMARY KEY AUTOINCREMENT,
	kind          TEXT NOT NULL DEFAULT 'riff',
	situation     TEXT NOT NULL,
	triggers_json TEXT NOT NULL DEFAULT '[]',
	style         TEXT NOT NULL,
	style_norm    TEXT NOT NULL,
	status        TEXT NOT NULL DEFAULT 'active',
	seen_count    INTEGER NOT NULL DEFAULT 1,
	source_seq    INTEGER NOT NULL DEFAULT 0,
	created_by    TEXT NOT NULL DEFAULT 'ai',
	last_seen_at  TEXT NOT NULL,
	last_used_at  TEXT NOT NULL DEFAULT '',
	updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_meme_expressions_status ON meme_expressions(status);
CREATE INDEX IF NOT EXISTS idx_meme_expressions_norm ON meme_expressions(style_norm);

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
	exprs, err := s.loadAllExpressions()
	if err != nil {
		return err
	}
	s.jargons = jargons
	s.exprs = exprs
	s.cacheValid = true
	return nil
}

// Snapshot returns copies of all cached jargons and expressions for zero-DB-hit turn matching.
func (s *Store) Snapshot() ([]Jargon, []Expression, error) {
	s.cacheMu.RLock()
	if s.cacheValid {
		j := append([]Jargon(nil), s.jargons...)
		e := append([]Expression(nil), s.exprs...)
		s.cacheMu.RUnlock()
		return j, e, nil
	}
	s.cacheMu.RUnlock()

	s.cacheMu.Lock()
	defer s.cacheMu.Unlock()
	if err := s.ensureCacheLocked(); err != nil {
		return nil, nil, err
	}
	return append([]Jargon(nil), s.jargons...), append([]Expression(nil), s.exprs...), nil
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

func (s *Store) loadAllExpressions() ([]Expression, error) {
	rows, err := s.db.Query(
		`SELECT id, kind, situation, triggers_json, style, style_norm, status, seen_count, source_seq, created_by, last_seen_at, last_used_at, updated_at
		 FROM meme_expressions ORDER BY id ASC`,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return scanExpressions(rows)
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

func scanExpressions(rows *sql.Rows) ([]Expression, error) {
	var out []Expression
	for rows.Next() {
		var e Expression
		var trigJSON, lastSeen, lastUsed, updated string
		if err := rows.Scan(
			&e.ID, &e.Kind, &e.Situation, &trigJSON, &e.Style, &e.StyleNorm,
			&e.Status, &e.SeenCount, &e.SourceSeq, &e.CreatedBy, &lastSeen, &lastUsed, &updated,
		); err != nil {
			return nil, err
		}
		_ = json.Unmarshal([]byte(trigJSON), &e.Triggers)
		e.LastSeenAt, _ = time.Parse(time.RFC3339Nano, lastSeen)
		if lastUsed != "" {
			e.LastUsedAt, _ = time.Parse(time.RFC3339Nano, lastUsed)
		}
		e.UpdatedAt, _ = time.Parse(time.RFC3339Nano, updated)
		out = append(out, e)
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

// UpsertExpression inserts a new expression or merges it into a similar existing entry.
// Disabled entries still participate in similarity checks so rejected/muted phrasing is never resurrected.
func (s *Store) UpsertExpression(kind, situation string, triggers []string, style, status, createdBy string, sourceSeq int64, now time.Time) (Expression, bool, error) {
	situation = strings.TrimSpace(situation)
	style = strings.TrimSpace(style)
	norm := NormalizeStyle(style)
	if situation == "" || norm == "" {
		return Expression{}, false, fmt.Errorf("situation and style are required")
	}
	if kind != ExprKindPhrasing {
		kind = ExprKindRiff
	}
	if status == "" {
		status = ExprActive
	}
	if createdBy == "" {
		createdBy = "ai"
	}
	cleanTrig := cleanTriggers(triggers)

	existing, err := s.loadAllExpressions()
	if err != nil {
		return Expression{}, false, err
	}
	candStyleBG := BigramSet(style)
	candSitBG := BigramSet(situation)

	for _, ex := range existing {
		matched := ex.StyleNorm == norm
		if !matched && len(candStyleBG) >= 2 {
			if Jaccard(candStyleBG, BigramSet(ex.Style)) >= 0.72 {
				matched = true
			}
		}
		if !matched && len(candSitBG) >= 2 && hasTriggerOverlap(cleanTrig, ex.Triggers) {
			if Jaccard(candSitBG, BigramSet(ex.Situation)) >= 0.75 {
				matched = true
			}
		}
		if !matched {
			continue
		}
		if ex.Status == ExprDisabled {
			return ex, false, nil
		}
		mergedTrig := mergeTriggers(ex.Triggers, cleanTrig)
		trigBytes, _ := json.Marshal(mergedTrig)
		nowStr := now.UTC().Format(time.RFC3339Nano)
		newStatus := ex.Status
		if status == ExprPinned {
			newStatus = ExprPinned
		}
		newCount := ex.SeenCount + 1
		if _, uerr := s.db.Exec(
			`UPDATE meme_expressions SET triggers_json = ?, seen_count = ?, status = ?, last_seen_at = ?, updated_at = ? WHERE id = ?`,
			string(trigBytes), newCount, newStatus, nowStr, nowStr, ex.ID,
		); uerr != nil {
			return Expression{}, false, uerr
		}
		ex.Triggers = mergedTrig
		ex.SeenCount = newCount
		ex.Status = newStatus
		ex.LastSeenAt = now.UTC()
		ex.UpdatedAt = now.UTC()
		s.invalidateCache()
		return ex, false, nil
	}

	trigBytes, _ := json.Marshal(cleanTrig)
	nowStr := now.UTC().Format(time.RFC3339Nano)
	res, err := s.db.Exec(
		`INSERT INTO meme_expressions (kind, situation, triggers_json, style, style_norm, status, seen_count, source_seq, created_by, last_seen_at, last_used_at, updated_at)
		 VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, '', ?)`,
		kind, situation, string(trigBytes), style, norm, status, sourceSeq, createdBy, nowStr, nowStr,
	)
	if err != nil {
		return Expression{}, false, err
	}
	id, _ := res.LastInsertId()
	s.invalidateCache()
	return Expression{
		ID:         id,
		Kind:       kind,
		Situation:  situation,
		Triggers:   cleanTrig,
		Style:      style,
		StyleNorm:  norm,
		Status:     status,
		SeenCount:  1,
		SourceSeq:  sourceSeq,
		CreatedBy:  createdBy,
		LastSeenAt: now.UTC(),
		UpdatedAt:  now.UTC(),
	}, true, nil
}

func cleanTriggers(in []string) []string {
	seen := make(map[string]bool)
	var out []string
	for _, raw := range in {
		t := strings.TrimSpace(raw)
		n := NormalizeTerm(t)
		if n == "" || seen[n] || len([]rune(n)) > 16 {
			continue
		}
		seen[n] = true
		out = append(out, t)
		if len(out) >= 12 {
			break
		}
	}
	return out
}

func mergeTriggers(a, b []string) []string {
	combined := make([]string, 0, len(a)+len(b))
	combined = append(combined, a...)
	combined = append(combined, b...)
	return cleanTriggers(combined)
}

func hasTriggerOverlap(a, b []string) bool {
	if len(a) == 0 || len(b) == 0 {
		return false
	}
	set := make(map[string]bool, len(a))
	for _, x := range a {
		set[NormalizeTerm(x)] = true
	}
	for _, y := range b {
		if set[NormalizeTerm(y)] {
			return true
		}
	}
	return false
}

// MarkExpressionsUsed updates last_used_at in both SQLite and the live read cache.
func (s *Store) MarkExpressionsUsed(ids []int64, now time.Time) error {
	if len(ids) == 0 {
		return nil
	}
	nowUTC := now.UTC()
	nowStr := nowUTC.Format(time.RFC3339Nano)
	idSet := make(map[int64]bool, len(ids))
	tx, err := s.db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	for _, id := range ids {
		idSet[id] = true
		if _, err := tx.Exec(`UPDATE meme_expressions SET last_used_at = ? WHERE id = ?`, nowStr, id); err != nil {
			return err
		}
	}
	if err := tx.Commit(); err != nil {
		return err
	}

	s.cacheMu.Lock()
	if s.cacheValid {
		for i := range s.exprs {
			if idSet[s.exprs[i].ID] {
				s.exprs[i].LastUsedAt = nowUTC
			}
		}
	}
	s.cacheMu.Unlock()
	return nil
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

// SetExpressionStatus updates the status of an expression by ID.
func (s *Store) SetExpressionStatus(id int64, status string) (bool, error) {
	res, err := s.db.Exec(
		`UPDATE meme_expressions SET status = ?, updated_at = ? WHERE id = ?`,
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

// DisableByQuery disables matching jargon or expression items containing query (case-insensitive).
func (s *Store) DisableByQuery(query string) (int, int, error) {
	q := strings.TrimSpace(query)
	if q == "" {
		return 0, 0, fmt.Errorf("query is required")
	}
	like := "%" + q + "%"
	nowStr := time.Now().UTC().Format(time.RFC3339Nano)
	res1, err := s.db.Exec(
		`UPDATE meme_jargons SET status = ?, updated_at = ? WHERE status != ? AND (term LIKE ? OR term_norm LIKE ? OR meaning LIKE ?)`,
		JargonDisabled, nowStr, JargonDisabled, like, "%"+NormalizeTerm(q)+"%", like,
	)
	if err != nil {
		return 0, 0, err
	}
	res2, err := s.db.Exec(
		`UPDATE meme_expressions SET status = ?, updated_at = ? WHERE status != ? AND (style LIKE ? OR situation LIKE ? OR triggers_json LIKE ?)`,
		ExprDisabled, nowStr, ExprDisabled, like, like, like,
	)
	if err != nil {
		return 0, 0, err
	}
	n1, _ := res1.RowsAffected()
	n2, _ := res2.RowsAffected()
	if n1 > 0 || n2 > 0 {
		s.invalidateCache()
	}
	return int(n1), int(n2), nil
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

// ListExpressions queries expressions optionally filtered by status and keyword, ordered by seen_count desc.
func (s *Store) ListExpressions(status, query string, limit int) ([]Expression, error) {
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
		conds = append(conds, "(situation LIKE ? OR style LIKE ? OR triggers_json LIKE ?)")
		args = append(args, like, like, like)
	}
	q := `SELECT id, kind, situation, triggers_json, style, style_norm, status, seen_count, source_seq, created_by, last_seen_at, last_used_at, updated_at FROM meme_expressions`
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
	return scanExpressions(rows)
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

// Stats returns counts grouped by status across jargons and expressions.
func (s *Store) Stats() (Stats, error) {
	var st Stats
	rows, err := s.db.Query(`SELECT status, COUNT(*) FROM meme_jargons GROUP BY status`)
	if err != nil {
		return st, err
	}
	for rows.Next() {
		var status string
		var cnt int
		if err := rows.Scan(&status, &cnt); err != nil {
			rows.Close()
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
	rows.Close()

	rows2, err := s.db.Query(`SELECT status, COUNT(*) FROM meme_expressions GROUP BY status`)
	if err != nil {
		return st, err
	}
	for rows2.Next() {
		var status string
		var cnt int
		if err := rows2.Scan(&status, &cnt); err != nil {
			rows2.Close()
			return st, err
		}
		st.ExprTotal += cnt
		switch status {
		case ExprActive:
			st.ExprActive += cnt
		case ExprPinned:
			st.ExprPinned += cnt
		case ExprDisabled:
			st.ExprDisabled += cnt
		}
	}
	rows2.Close()
	return st, nil
}
