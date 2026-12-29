package meme

import (
	"database/sql"
	"encoding/json"
	"fmt"
	"strings"
	"time"
)

type sqliteMemeBackend struct {
	db *sql.DB
}

func newSQLiteMemeBackend(db *sql.DB) (*sqliteMemeBackend, error) {
	if db == nil {
		return nil, fmt.Errorf("meme sqlite store requires non-nil db")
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
		return nil, fmt.Errorf("init meme sqlite schema: %w", err)
	}
	return &sqliteMemeBackend{db: db}, nil
}

func (s *sqliteMemeBackend) loadAllJargons() ([]Jargon, error) {
	rows, err := s.db.Query(
		`SELECT id, term, term_norm, match_mode, meaning, vibe, status, seen_count, last_inferred_count, evidence_seqs, created_by, last_seen_at, updated_at
		 FROM meme_jargons ORDER BY id ASC`,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return scanSQLiteJargons(rows)
}

func scanSQLiteJargons(rows *sql.Rows) ([]Jargon, error) {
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

func (s *sqliteMemeBackend) getCursor(channel, learner string) (int64, time.Time, error) {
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

func (s *sqliteMemeBackend) setCursor(channel, learner string, lastSeq int64, runAt time.Time) error {
	_, err := s.db.Exec(
		`INSERT INTO meme_cursors (channel, learner, last_seq, last_run_at) VALUES (?, ?, ?, ?)
		 ON CONFLICT(channel, learner) DO UPDATE SET
		   last_seq = MAX(meme_cursors.last_seq, excluded.last_seq),
		   last_run_at = excluded.last_run_at`,
		channel, learner, lastSeq, runAt.UTC().Format(time.RFC3339Nano),
	)
	return err
}

func (s *sqliteMemeBackend) recordJargonSighting(term string, evidenceSeq int64, now time.Time) (Jargon, error) {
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
		if seqs == nil {
			evBytes = []byte("[]")
		}
		res, ierr := s.db.Exec(
			`INSERT INTO meme_jargons (term, term_norm, match_mode, meaning, vibe, status, seen_count, last_inferred_count, evidence_seqs, created_by, last_seen_at, updated_at)
			 VALUES (?, ?, ?, '', '', ?, 1, 0, ?, 'ai', ?, ?)`,
			term, norm, MatchAuto, JargonCandidate, string(evBytes), nowStr, nowStr,
		)
		if ierr != nil {
			return Jargon{}, ierr
		}
		id, _ := res.LastInsertId()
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
	if cur.EvidenceSeqs == nil {
		evBytes = []byte("[]")
	}
	if _, uerr := s.db.Exec(
		`UPDATE meme_jargons SET seen_count = ?, evidence_seqs = ?, last_seen_at = ?, updated_at = ? WHERE id = ?`,
		cur.SeenCount, string(evBytes), nowStr, nowStr, cur.ID,
	); uerr != nil {
		return Jargon{}, uerr
	}
	cur.LastSeenAt = now.UTC()
	cur.UpdatedAt = now.UTC()
	return cur, nil
}

func (s *sqliteMemeBackend) syncJargon(j Jargon) error {
	evBytes, _ := json.Marshal(j.EvidenceSeqs)
	if j.EvidenceSeqs == nil {
		evBytes = []byte("[]")
	}
	lastSeen := j.LastSeenAt.UTC().Format(time.RFC3339Nano)
	updated := j.UpdatedAt.UTC().Format(time.RFC3339Nano)
	if j.ID > 0 {
		_, err := s.db.Exec(
			`INSERT INTO meme_jargons (id, term, term_norm, match_mode, meaning, vibe, status, seen_count, last_inferred_count, evidence_seqs, created_by, last_seen_at, updated_at)
			 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
			 ON CONFLICT(term_norm) DO UPDATE SET
			   term = excluded.term,
			   match_mode = excluded.match_mode,
			   meaning = excluded.meaning,
			   vibe = excluded.vibe,
			   status = excluded.status,
			   seen_count = excluded.seen_count,
			   last_inferred_count = excluded.last_inferred_count,
			   evidence_seqs = excluded.evidence_seqs,
			   created_by = excluded.created_by,
			   last_seen_at = excluded.last_seen_at,
			   updated_at = excluded.updated_at`,
			j.ID, j.Term, j.TermNorm, j.MatchMode, j.Meaning, j.Vibe, j.Status,
			j.SeenCount, j.LastInferredCount, string(evBytes), j.CreatedBy, lastSeen, updated,
		)
		return err
	}
	_, err := s.db.Exec(
		`INSERT INTO meme_jargons (term, term_norm, match_mode, meaning, vibe, status, seen_count, last_inferred_count, evidence_seqs, created_by, last_seen_at, updated_at)
		 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
		 ON CONFLICT(term_norm) DO UPDATE SET
		   term = excluded.term,
		   match_mode = excluded.match_mode,
		   meaning = excluded.meaning,
		   vibe = excluded.vibe,
		   status = excluded.status,
		   seen_count = excluded.seen_count,
		   last_inferred_count = excluded.last_inferred_count,
		   evidence_seqs = excluded.evidence_seqs,
		   created_by = excluded.created_by,
		   last_seen_at = excluded.last_seen_at,
		   updated_at = excluded.updated_at`,
		j.Term, j.TermNorm, j.MatchMode, j.Meaning, j.Vibe, j.Status,
		j.SeenCount, j.LastInferredCount, string(evBytes), j.CreatedBy, lastSeen, updated,
	)
	return err
}

func (s *sqliteMemeBackend) updateJargonInference(id int64, status, meaning, vibe string, inferredCount int, now time.Time) error {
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
	return err
}

func (s *sqliteMemeBackend) pinJargon(term, meaning, vibe, matchMode string, now time.Time) (Jargon, error) {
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
	return s.getJargonByNorm(norm)
}

func (s *sqliteMemeBackend) getJargonByNorm(norm string) (Jargon, error) {
	rows, err := s.db.Query(
		`SELECT id, term, term_norm, match_mode, meaning, vibe, status, seen_count, last_inferred_count, evidence_seqs, created_by, last_seen_at, updated_at
		 FROM meme_jargons WHERE term_norm = ?`,
		NormalizeTerm(norm),
	)
	if err != nil {
		return Jargon{}, err
	}
	defer rows.Close()
	items, err := scanSQLiteJargons(rows)
	if err != nil {
		return Jargon{}, err
	}
	if len(items) == 0 {
		return Jargon{}, sql.ErrNoRows
	}
	return items[0], nil
}

func (s *sqliteMemeBackend) getJargonByID(id int64) (Jargon, error) {
	rows, err := s.db.Query(
		`SELECT id, term, term_norm, match_mode, meaning, vibe, status, seen_count, last_inferred_count, evidence_seqs, created_by, last_seen_at, updated_at
		 FROM meme_jargons WHERE id = ?`,
		id,
	)
	if err != nil {
		return Jargon{}, err
	}
	defer rows.Close()
	items, err := scanSQLiteJargons(rows)
	if err != nil {
		return Jargon{}, err
	}
	if len(items) == 0 {
		return Jargon{}, sql.ErrNoRows
	}
	return items[0], nil
}

func (s *sqliteMemeBackend) setJargonStatus(id int64, status string) (bool, error) {
	res, err := s.db.Exec(
		`UPDATE meme_jargons SET status = ?, updated_at = ? WHERE id = ?`,
		status, time.Now().UTC().Format(time.RFC3339Nano), id,
	)
	if err != nil {
		return false, err
	}
	n, _ := res.RowsAffected()
	return n > 0, nil
}

func (s *sqliteMemeBackend) disableByQuery(query string) (int, error) {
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
	return int(n), nil
}

func (s *sqliteMemeBackend) listJargons(status, query string, limit int) ([]Jargon, error) {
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
	return scanSQLiteJargons(rows)
}

func (s *sqliteMemeBackend) appendInferenceLog(entry InferenceLog) error {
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

func (s *sqliteMemeBackend) getInferenceLogs(jargonID int64, limit int) ([]InferenceLog, error) {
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

func (s *sqliteMemeBackend) pruneStaleCandidates(olderThan time.Time, maxSeen int) (int64, error) {
	if maxSeen <= 0 {
		maxSeen = 2
	}
	res, err := s.db.Exec(
		`DELETE FROM meme_jargons WHERE status = ? AND seen_count <= ? AND last_seen_at < ?`,
		JargonCandidate, maxSeen, olderThan.UTC().Format(time.RFC3339Nano),
	)
	if err != nil {
		return 0, err
	}
	n, _ := res.RowsAffected()
	return n, nil
}

func (s *sqliteMemeBackend) stats() (Stats, error) {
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
