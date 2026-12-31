package memory

import (
	"database/sql"
	"fmt"
	"path/filepath"
	"strings"
	"time"

	_ "modernc.org/sqlite"
)

type sqliteStore struct {
	db  *sql.DB
	loc *time.Location
}

func openSQLiteStore(dataDir string, loc *time.Location) (*sqliteStore, error) {
	if loc == nil {
		loc = time.UTC
	}
	dbPath := filepath.Join(dataDir, "state.db")
	db, err := sql.Open("sqlite", dbPath+"?_pragma=journal_mode(WAL)&_pragma=busy_timeout(5000)&_pragma=foreign_keys(ON)")
	if err != nil {
		return nil, fmt.Errorf("open sqlite %s: %w", dbPath, err)
	}
	// Single connection keeps SQLite writes strictly serialized without lock contention.
	db.SetMaxOpenConns(1)

	schema := `
CREATE TABLE IF NOT EXISTS events (
	seq        INTEGER PRIMARY KEY AUTOINCREMENT,
	id         TEXT UNIQUE NOT NULL,
	source     TEXT NOT NULL,
	channel    TEXT NOT NULL,
	role       TEXT NOT NULL,
	actor_id   TEXT NOT NULL DEFAULT '',
	actor_name TEXT NOT NULL DEFAULT '',
	kind       TEXT NOT NULL DEFAULT 'message',
	content    TEXT NOT NULL DEFAULT '',
	media_json TEXT NOT NULL DEFAULT '[]',
	ts         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_channel_seq ON events(channel, seq DESC);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS events_fts USING fts5(
	content,
	actor_name,
	channel,
	content='events',
	content_rowid='seq',
	tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS events_ai AFTER INSERT ON events BEGIN
	INSERT INTO events_fts(rowid, content, actor_name, channel)
	VALUES (new.seq, new.content, new.actor_name, new.channel);
END;

CREATE TABLE IF NOT EXISTS wakes (
	id         TEXT PRIMARY KEY,
	due_at     TEXT NOT NULL,
	channel    TEXT NOT NULL DEFAULT '',
	note       TEXT NOT NULL,
	status     TEXT NOT NULL DEFAULT 'pending',
	created_at TEXT NOT NULL,
	fired_at   TEXT NOT NULL DEFAULT '',
	recur_rule TEXT NOT NULL DEFAULT '',
	exec_cmd   TEXT NOT NULL DEFAULT '',
	exec_mode  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_wakes_pending_due ON wakes(status, due_at);

CREATE TABLE IF NOT EXISTS jobs (
	id         TEXT PRIMARY KEY,
	command    TEXT NOT NULL,
	channel    TEXT NOT NULL DEFAULT '',
	status     TEXT NOT NULL,
	output     TEXT NOT NULL DEFAULT '',
	started_at TEXT NOT NULL,
	ended_at   TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS feed_items (
	id           TEXT PRIMARY KEY,
	source       TEXT NOT NULL,
	title        TEXT NOT NULL,
	link         TEXT NOT NULL DEFAULT '',
	summary      TEXT NOT NULL DEFAULT '',
	published_at TEXT NOT NULL DEFAULT '',
	fetched_at   TEXT NOT NULL,
	seen         INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_feed_seen_fetched ON feed_items(seen, fetched_at DESC);

CREATE TABLE IF NOT EXISTS kv (
	k TEXT PRIMARY KEY,
	v TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_turns (
	trace_id          TEXT PRIMARY KEY,
	parent_trace_id   TEXT NOT NULL DEFAULT '',
	root_trace_id     TEXT NOT NULL DEFAULT '',
	kind              TEXT NOT NULL DEFAULT 'turn',
	source            TEXT NOT NULL DEFAULT '',
	trigger_kind      TEXT NOT NULL DEFAULT '',
	channel           TEXT NOT NULL DEFAULT '',
	actor_id          TEXT NOT NULL DEFAULT '',
	actor_name        TEXT NOT NULL DEFAULT '',
	is_master         INTEGER NOT NULL DEFAULT 0,
	trigger_event_ids TEXT NOT NULL DEFAULT '[]',
	trigger_summary   TEXT NOT NULL DEFAULT '',
	model             TEXT NOT NULL DEFAULT '',
	status            TEXT NOT NULL DEFAULT 'running',
	error_text        TEXT NOT NULL DEFAULT '',
	steps             INTEGER NOT NULL DEFAULT 0,
	tool_count        INTEGER NOT NULL DEFAULT 0,
	tools_json        TEXT NOT NULL DEFAULT '[]',
	sent_count        INTEGER NOT NULL DEFAULT 0,
	prompt_tokens     INTEGER NOT NULL DEFAULT 0,
	cached_tokens     INTEGER NOT NULL DEFAULT 0,
	completion_tokens INTEGER NOT NULL DEFAULT 0,
	total_tokens      INTEGER NOT NULL DEFAULT 0,
	llm_ms            INTEGER NOT NULL DEFAULT 0,
	tool_ms           INTEGER NOT NULL DEFAULT 0,
	elapsed_ms        INTEGER NOT NULL DEFAULT 0,
	thought           TEXT NOT NULL DEFAULT '',
	meta_json         TEXT NOT NULL DEFAULT '{}',
	started_at        TEXT NOT NULL,
	ended_at          TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_audit_turns_started ON audit_turns(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_turns_channel_started ON audit_turns(channel, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_turns_root_started ON audit_turns(root_trace_id, started_at ASC);
CREATE INDEX IF NOT EXISTS idx_audit_turns_status_started ON audit_turns(status, started_at DESC);

CREATE TABLE IF NOT EXISTS audit_tool_calls (
	seq            INTEGER PRIMARY KEY AUTOINCREMENT,
	trace_id       TEXT NOT NULL,
	root_trace_id  TEXT NOT NULL DEFAULT '',
	runner         TEXT NOT NULL DEFAULT 'main',
	step           INTEGER NOT NULL DEFAULT 0,
	call_index     INTEGER NOT NULL DEFAULT 0,
	tool_call_id   TEXT NOT NULL DEFAULT '',
	tool_name      TEXT NOT NULL,
	resolved_tool  TEXT NOT NULL,
	tool_group     TEXT NOT NULL DEFAULT '',
	channel        TEXT NOT NULL DEFAULT '',
	actor_id       TEXT NOT NULL DEFAULT '',
	actor_name     TEXT NOT NULL DEFAULT '',
	is_master      INTEGER NOT NULL DEFAULT 0,
	arguments_json TEXT NOT NULL DEFAULT '{}',
	output_text    TEXT NOT NULL DEFAULT '',
	output_bytes   INTEGER NOT NULL DEFAULT 0,
	media_json     TEXT NOT NULL DEFAULT '[]',
	status         TEXT NOT NULL DEFAULT 'ok',
	is_error       INTEGER NOT NULL DEFAULT 0,
	end_turn       INTEGER NOT NULL DEFAULT 0,
	concurrent     INTEGER NOT NULL DEFAULT 0,
	duration_ms    INTEGER NOT NULL DEFAULT 0,
	started_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_tool_calls_trace ON audit_tool_calls(trace_id, step ASC, call_index ASC);
CREATE INDEX IF NOT EXISTS idx_audit_tool_calls_root ON audit_tool_calls(root_trace_id, seq ASC);
CREATE INDEX IF NOT EXISTS idx_audit_tool_calls_started ON audit_tool_calls(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_tool_calls_tool ON audit_tool_calls(resolved_tool, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_tool_calls_channel ON audit_tool_calls(channel, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_tool_calls_status ON audit_tool_calls(status, started_at DESC);

CREATE TABLE IF NOT EXISTS audit_logs (
	seq             INTEGER PRIMARY KEY AUTOINCREMENT,
	trace_id        TEXT NOT NULL DEFAULT '',
	parent_trace_id TEXT NOT NULL DEFAULT '',
	root_trace_id   TEXT NOT NULL DEFAULT '',
	category        TEXT NOT NULL,
	action          TEXT NOT NULL,
	channel         TEXT NOT NULL DEFAULT '',
	actor_id        TEXT NOT NULL DEFAULT '',
	actor_name      TEXT NOT NULL DEFAULT '',
	target          TEXT NOT NULL DEFAULT '',
	status          TEXT NOT NULL DEFAULT 'ok',
	duration_ms     INTEGER NOT NULL DEFAULT 0,
	summary         TEXT NOT NULL DEFAULT '',
	detail_json     TEXT NOT NULL DEFAULT '{}',
	ts              TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_logs_ts ON audit_logs(ts DESC);
CREATE INDEX IF NOT EXISTS idx_audit_logs_cat_action ON audit_logs(category, action, ts DESC);
CREATE INDEX IF NOT EXISTS idx_audit_logs_trace ON audit_logs(trace_id, seq ASC);
CREATE INDEX IF NOT EXISTS idx_audit_logs_root ON audit_logs(root_trace_id, seq ASC);
CREATE INDEX IF NOT EXISTS idx_audit_logs_channel ON audit_logs(channel, ts DESC);
CREATE INDEX IF NOT EXISTS idx_audit_logs_status ON audit_logs(status, ts DESC);
`
	if _, err := db.Exec(schema); err != nil {
		_ = db.Close()
		return nil, fmt.Errorf("init schema: %w", err)
	}
	if err := ensureSQLiteWakeColumns(db); err != nil {
		_ = db.Close()
		return nil, fmt.Errorf("migrate wakes schema: %w", err)
	}
	return &sqliteStore{db: db, loc: loc}, nil
}

func ensureSQLiteWakeColumns(db *sql.DB) error {
	rows, err := db.Query(`PRAGMA table_info(wakes)`)
	if err != nil {
		return err
	}
	existing := make(map[string]bool)
	for rows.Next() {
		var cid int
		var name, ctype string
		var notnull int
		var dflt sql.NullString
		var pk int
		if err := rows.Scan(&cid, &name, &ctype, &notnull, &dflt, &pk); err == nil {
			existing[strings.ToLower(name)] = true
		}
	}
	rows.Close()
	for _, col := range []string{"recur_rule", "exec_cmd", "exec_mode"} {
		if existing[col] {
			continue
		}
		if _, err := db.Exec(`ALTER TABLE wakes ADD COLUMN ` + col + ` TEXT NOT NULL DEFAULT ''`); err != nil {
			return err
		}
	}
	return nil
}

func (s *sqliteStore) Close() error {
	if s == nil || s.db == nil {
		return nil
	}
	return s.db.Close()
}

func (s *sqliteStore) AppendEvent(e HistoryEntry) error {
	_, _, err := s.appendEventWithSeq(e)
	return err
}

func (s *sqliteStore) appendEventWithSeq(e HistoryEntry) (int64, bool, error) {
	media := normalizeMediaJSON(e.MediaJSON)
	ts := e.Timestamp.UTC().Format(time.RFC3339Nano)
	var res sql.Result
	var err error
	if e.Seq > 0 {
		res, err = s.db.Exec(
			`INSERT OR IGNORE INTO events (seq, id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts)
			 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
			e.Seq, e.ID, e.Source, e.Channel, e.Role, e.ActorID, e.ActorName, e.Kind, e.Content, media, ts,
		)
	} else {
		res, err = s.db.Exec(
			`INSERT OR IGNORE INTO events (id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts)
			 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
			e.ID, e.Source, e.Channel, e.Role, e.ActorID, e.ActorName, e.Kind, e.Content, media, ts,
		)
	}
	if err != nil {
		return 0, false, err
	}
	affected, _ := res.RowsAffected()
	if affected == 0 {
		return 0, false, nil
	}
	if e.Seq > 0 {
		return e.Seq, true, nil
	}
	seq, _ := res.LastInsertId()
	return seq, true, nil
}

func (s *sqliteStore) UpdateEventStickerCaption(eventID, stickerPath, caption string) error {
	if s == nil || s.db == nil || strings.TrimSpace(eventID) == "" || strings.TrimSpace(caption) == "" {
		return nil
	}
	var raw string
	if err := s.db.QueryRow(`SELECT media_json FROM events WHERE id = ?`, eventID).Scan(&raw); err != nil {
		return err
	}
	updated, changed, err := updateStickerCaptionInMediaJSON(raw, stickerPath, caption)
	if err != nil || !changed {
		return err
	}
	_, err = s.db.Exec(`UPDATE events SET media_json = ? WHERE id = ?`, updated, eventID)
	return err
}

func (s *sqliteStore) RecentChannelEvents(channel string, limit int) ([]HistoryEntry, error) {
	if limit <= 0 {
		limit = 30
	}
	rows, err := s.db.Query(
		`SELECT seq, id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts
		 FROM events WHERE channel = ? ORDER BY seq DESC LIMIT ?`,
		channel, limit,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items, err := scanSQLiteHistory(rows)
	if err != nil {
		return nil, err
	}
	for i, j := 0, len(items)-1; i < j; i, j = i+1, j-1 {
		items[i], items[j] = items[j], items[i]
	}
	return items, nil
}

func (s *sqliteStore) ChannelEventsAfterSeq(channel string, afterSeq int64, limit int) ([]HistoryEntry, error) {
	if limit <= 0 {
		limit = 60
	}
	rows, err := s.db.Query(
		`SELECT seq, id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts
		 FROM events WHERE channel = ? AND seq > ? ORDER BY seq ASC LIMIT ?`,
		channel, afterSeq, limit,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return scanSQLiteHistory(rows)
}

func formatSQLiteTimeBound(t time.Time) string {
	u := t.UTC()
	if u.Nanosecond() == 0 {
		// Omitting trailing 'Z' makes lexicographical >= and < exact across both
		// "...:SSZ" and "...:SS.nnnnnnZ" RFC3339Nano strings stored in SQLite.
		return u.Format("2006-01-02T15:04:05")
	}
	return u.Format(time.RFC3339Nano)
}

func (s *sqliteStore) SearchHistoryWithOptions(opts HistorySearchOptions) ([]HistoryEntry, error) {
	groups := parseHistoryQueryGroups(opts.Query)
	channel := strings.TrimSpace(opts.Channel)
	actor := strings.TrimSpace(opts.Actor)
	if len(groups) == 0 && channel == "" && actor == "" && opts.Since.IsZero() && opts.Until.IsZero() && !opts.HasMedia {
		return nil, nil
	}
	limit := opts.Limit
	if limit <= 0 || limit > 50 {
		limit = 20
	}

	// Try FTS5 first when there is a single plain keyword without extra actor/time/media filters.
	if len(groups) == 1 && len(groups[0]) == 1 && actor == "" && opts.Since.IsZero() && opts.Until.IsZero() && !opts.HasMedia {
		ftsQuery := `"` + strings.ReplaceAll(groups[0][0], `"`, `""`) + `"`
		var rows *sql.Rows
		var err error
		if channel != "" {
			rows, err = s.db.Query(
				`SELECT e.seq, e.id, e.source, e.channel, e.role, e.actor_id, e.actor_name, e.kind, e.content, e.media_json, e.ts
				 FROM events_fts f JOIN events e ON e.seq = f.rowid
				 WHERE events_fts MATCH ? AND e.channel = ?
				 ORDER BY e.seq DESC LIMIT ?`,
				ftsQuery, channel, limit,
			)
		} else {
			rows, err = s.db.Query(
				`SELECT e.seq, e.id, e.source, e.channel, e.role, e.actor_id, e.actor_name, e.kind, e.content, e.media_json, e.ts
				 FROM events_fts f JOIN events e ON e.seq = f.rowid
				 WHERE events_fts MATCH ?
				 ORDER BY e.seq DESC LIMIT ?`,
				ftsQuery, limit,
			)
		}
		if err == nil {
			items, serr := scanSQLiteHistory(rows)
			rows.Close()
			if serr == nil && len(items) > 0 {
				return items, nil
			}
		}
	}

	var conds []string
	var args []any
	if channel != "" {
		conds = append(conds, "channel = ?")
		args = append(args, channel)
	}
	if actor != "" {
		likeActor := "%" + actor + "%"
		conds = append(conds, "(actor_name LIKE ? OR actor_id = ?)")
		args = append(args, likeActor, actor)
	}
	if !opts.Since.IsZero() {
		conds = append(conds, "ts >= ?")
		args = append(args, formatSQLiteTimeBound(opts.Since))
	}
	if !opts.Until.IsZero() {
		conds = append(conds, "ts < ?")
		args = append(args, formatSQLiteTimeBound(opts.Until))
	}
	if opts.HasMedia {
		conds = append(conds, "media_json NOT IN ('', '[]', 'null')")
	}
	for _, alts := range groups {
		orParts := make([]string, 0, len(alts))
		for _, tok := range alts {
			like := "%" + tok + "%"
			orParts = append(orParts, "(content LIKE ? OR actor_name LIKE ? OR media_json LIKE ?)")
			args = append(args, like, like, like)
		}
		if len(orParts) == 1 {
			conds = append(conds, orParts[0])
		} else {
			conds = append(conds, "("+strings.Join(orParts, " OR ")+")")
		}
	}
	sqlStr := `SELECT seq, id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts FROM events`
	if len(conds) > 0 {
		sqlStr += " WHERE " + strings.Join(conds, " AND ")
	}
	sqlStr += " ORDER BY seq DESC LIMIT ?"
	args = append(args, limit)

	rows, err := s.db.Query(sqlStr, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return scanSQLiteHistory(rows)
}

func (s *sqliteStore) RecentChatSince(since time.Time, limit int) ([]HistoryEntry, error) {
	if limit <= 0 || limit > 300 {
		limit = 120
	}
	rows, err := s.db.Query(
		`SELECT seq, id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts
		 FROM events
		 WHERE role IN ('user', 'assistant') AND ts >= ?
		 ORDER BY seq DESC LIMIT ?`,
		since.UTC().Format(time.RFC3339Nano), limit,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items, err := scanSQLiteHistory(rows)
	if err != nil {
		return nil, err
	}
	for i, j := 0, len(items)-1; i < j; i, j = i+1, j-1 {
		items[i], items[j] = items[j], items[i]
	}
	return items, nil
}

func (s *sqliteStore) GetMeta(key string) (string, error) {
	var v string
	err := s.db.QueryRow(`SELECT v FROM kv WHERE k = ?`, key).Scan(&v)
	if err == sql.ErrNoRows {
		return "", nil
	}
	return v, err
}

func (s *sqliteStore) SetMeta(key, val string) error {
	_, err := s.db.Exec(`INSERT INTO kv (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v`, key, val)
	return err
}

func scanSQLiteHistory(rows *sql.Rows) ([]HistoryEntry, error) {
	var out []HistoryEntry
	for rows.Next() {
		var h HistoryEntry
		var tsStr string
		if err := rows.Scan(&h.Seq, &h.ID, &h.Source, &h.Channel, &h.Role, &h.ActorID, &h.ActorName, &h.Kind, &h.Content, &h.MediaJSON, &tsStr); err != nil {
			return nil, err
		}
		h.Timestamp = parseSQLiteTime(tsStr)
		out = append(out, h)
	}
	return out, rows.Err()
}

func parseSQLiteTime(tsStr string) time.Time {
	t, err := time.Parse(time.RFC3339Nano, tsStr)
	if err != nil {
		t, _ = time.Parse(time.RFC3339, tsStr)
	}
	return t
}

func (s *sqliteStore) ScheduleWake(w Wake) error {
	if w.Status == "" {
		w.Status = "pending"
	}
	if w.CreatedAt.IsZero() {
		w.CreatedAt = time.Now().UTC()
	}
	firedStr := ""
	if !w.FiredAt.IsZero() {
		firedStr = w.FiredAt.UTC().Format(time.RFC3339Nano)
	}
	_, err := s.db.Exec(
		`INSERT INTO wakes (id, due_at, channel, note, status, created_at, fired_at, recur_rule, exec_cmd, exec_mode)
		 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
		 ON CONFLICT(id) DO UPDATE SET
		   due_at=excluded.due_at,
		   channel=excluded.channel,
		   note=excluded.note,
		   status=excluded.status,
		   fired_at=excluded.fired_at,
		   recur_rule=excluded.recur_rule,
		   exec_cmd=excluded.exec_cmd,
		   exec_mode=excluded.exec_mode`,
		w.ID, w.DueAt.UTC().Format(time.RFC3339Nano), w.Channel, w.Note, w.Status,
		w.CreatedAt.UTC().Format(time.RFC3339Nano), firedStr,
		strings.TrimSpace(w.RecurRule), strings.TrimSpace(w.ExecCmd), strings.TrimSpace(w.ExecMode),
	)
	return err
}

func (s *sqliteStore) CancelWake(id string) (bool, error) {
	res, err := s.db.Exec(`UPDATE wakes SET status = 'cancelled' WHERE id = ? AND status = 'pending'`, id)
	if err != nil {
		return false, err
	}
	n, _ := res.RowsAffected()
	return n > 0, nil
}

func (s *sqliteStore) ListPendingWakes() ([]Wake, error) {
	rows, err := s.db.Query(
		`SELECT id, due_at, channel, note, status, created_at, fired_at, recur_rule, exec_cmd, exec_mode
		 FROM wakes WHERE status = 'pending' ORDER BY due_at ASC`,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []Wake
	for rows.Next() {
		var w Wake
		var dueStr, createdStr, firedStr string
		if err := rows.Scan(&w.ID, &dueStr, &w.Channel, &w.Note, &w.Status, &createdStr, &firedStr, &w.RecurRule, &w.ExecCmd, &w.ExecMode); err != nil {
			return nil, err
		}
		w.DueAt = parseSQLiteTime(dueStr)
		w.CreatedAt = parseSQLiteTime(createdStr)
		if firedStr != "" {
			w.FiredAt = parseSQLiteTime(firedStr)
		}
		out = append(out, w)
	}
	return out, rows.Err()
}

func (s *sqliteStore) ClaimDueWakes(now time.Time) ([]Wake, error) {
	nowUTC := now.UTC()
	nowStr := nowUTC.Format(time.RFC3339Nano)
	tx, err := s.db.Begin()
	if err != nil {
		return nil, err
	}
	defer tx.Rollback()

	rows, err := tx.Query(
		`SELECT id, due_at, channel, note, status, created_at, recur_rule, exec_cmd, exec_mode
		 FROM wakes WHERE status = 'pending' AND due_at <= ? ORDER BY due_at ASC`,
		nowStr,
	)
	if err != nil {
		return nil, err
	}
	var due []Wake
	for rows.Next() {
		var w Wake
		var dueStr, createdStr string
		if err := rows.Scan(&w.ID, &dueStr, &w.Channel, &w.Note, &w.Status, &createdStr, &w.RecurRule, &w.ExecCmd, &w.ExecMode); err != nil {
			rows.Close()
			return nil, err
		}
		w.DueAt = parseSQLiteTime(dueStr)
		w.CreatedAt = parseSQLiteTime(createdStr)
		due = append(due, w)
	}
	rows.Close()

	for i := range due {
		w := &due[i]
		w.FiredAt = nowUTC
		if rule := strings.TrimSpace(w.RecurRule); rule != "" {
			if nextDue, nerr := NextOccurrence(rule, nowUTC, s.loc); nerr == nil && !nextDue.IsZero() {
				w.NextDueAt = nextDue.UTC()
				if _, err := tx.Exec(
					`UPDATE wakes SET due_at = ?, fired_at = ? WHERE id = ?`,
					w.NextDueAt.Format(time.RFC3339Nano), nowStr, w.ID,
				); err != nil {
					return nil, err
				}
				continue
			}
		}
		if _, err := tx.Exec(`UPDATE wakes SET status = 'fired', fired_at = ? WHERE id = ?`, nowStr, w.ID); err != nil {
			return nil, err
		}
	}
	if err := tx.Commit(); err != nil {
		return nil, err
	}
	return due, nil
}

func (s *sqliteStore) markWakesFired(ids []string, firedAt time.Time) error {
	if len(ids) == 0 {
		return nil
	}
	nowStr := firedAt.UTC().Format(time.RFC3339Nano)
	tx, err := s.db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	for _, id := range ids {
		if _, err := tx.Exec(`UPDATE wakes SET status = 'fired', fired_at = ? WHERE id = ?`, nowStr, id); err != nil {
			return err
		}
	}
	return tx.Commit()
}

func (s *sqliteStore) rescheduleWake(id string, nextDue, firedAt time.Time) error {
	_, err := s.db.Exec(
		`UPDATE wakes SET due_at = ?, fired_at = ?, status = 'pending' WHERE id = ?`,
		nextDue.UTC().Format(time.RFC3339Nano), firedAt.UTC().Format(time.RFC3339Nano), id,
	)
	return err
}

func (s *sqliteStore) CountWakesSince(since time.Time) (int, error) {
	var n int
	err := s.db.QueryRow(
		`SELECT COUNT(*) FROM wakes WHERE created_at >= ? AND status != 'cancelled'`,
		since.UTC().Format(time.RFC3339Nano),
	).Scan(&n)
	return n, err
}

func (s *sqliteStore) SaveJob(j BackgroundJob) error {
	ended := ""
	if !j.EndedAt.IsZero() {
		ended = j.EndedAt.UTC().Format(time.RFC3339Nano)
	}
	_, err := s.db.Exec(
		`INSERT INTO jobs (id, command, channel, status, output, started_at, ended_at)
		 VALUES (?, ?, ?, ?, ?, ?, ?)
		 ON CONFLICT(id) DO UPDATE SET status=excluded.status, output=excluded.output, ended_at=excluded.ended_at`,
		j.ID, j.Command, j.Channel, j.Status, j.Output, j.StartedAt.UTC().Format(time.RFC3339Nano), ended,
	)
	return err
}

func (s *sqliteStore) UpsertFeedItem(item FeedItem) (bool, error) {
	if item.FetchedAt.IsZero() {
		item.FetchedAt = time.Now().UTC()
	}
	pub := ""
	if !item.PublishedAt.IsZero() {
		pub = item.PublishedAt.UTC().Format(time.RFC3339)
	}
	seenInt := 0
	if item.Seen {
		seenInt = 1
	}
	res, err := s.db.Exec(
		`INSERT OR IGNORE INTO feed_items (id, source, title, link, summary, published_at, fetched_at, seen)
		 VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
		item.ID, item.Source, item.Title, item.Link, item.Summary, pub, item.FetchedAt.UTC().Format(time.RFC3339Nano), seenInt,
	)
	if err != nil {
		return false, err
	}
	n, _ := res.RowsAffected()
	return n > 0, nil
}

func (s *sqliteStore) ListFeedItems(onlyUnread bool, limit int) ([]FeedItem, error) {
	if limit <= 0 || limit > 40 {
		limit = 15
	}
	query := `SELECT id, source, title, link, summary, published_at, fetched_at, seen FROM feed_items`
	if onlyUnread {
		query += ` WHERE seen = 0`
	}
	query += ` ORDER BY fetched_at DESC LIMIT ?`
	rows, err := s.db.Query(query, limit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []FeedItem
	for rows.Next() {
		var it FeedItem
		var pubStr, fetchStr string
		var seenInt int
		if err := rows.Scan(&it.ID, &it.Source, &it.Title, &it.Link, &it.Summary, &pubStr, &fetchStr, &seenInt); err != nil {
			return nil, err
		}
		if pubStr != "" {
			it.PublishedAt = parseSQLiteTime(pubStr)
		}
		it.FetchedAt = parseSQLiteTime(fetchStr)
		it.Seen = seenInt != 0
		out = append(out, it)
	}
	return out, rows.Err()
}

func (s *sqliteStore) MarkFeedRead(ids []string) error {
	if len(ids) == 0 {
		return nil
	}
	tx, err := s.db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	for _, id := range ids {
		if _, err := tx.Exec(`UPDATE feed_items SET seen = 1 WHERE id = ?`, id); err != nil {
			return err
		}
	}
	return tx.Commit()
}

func (s *sqliteStore) CountUnreadFeed() (int, error) {
	var n int
	err := s.db.QueryRow(`SELECT COUNT(*) FROM feed_items WHERE seen = 0`).Scan(&n)
	return n, err
}

func (s *sqliteStore) LastActivityTime() (time.Time, error) {
	var tsStr string
	err := s.db.QueryRow(`SELECT ts FROM events WHERE role = 'assistant' OR source IN ('wake', 'job') ORDER BY seq DESC LIMIT 1`).Scan(&tsStr)
	if err == sql.ErrNoRows {
		err = s.db.QueryRow(`SELECT ts FROM events ORDER BY seq DESC LIMIT 1`).Scan(&tsStr)
	}
	if err == sql.ErrNoRows {
		return time.Time{}, nil
	}
	if err != nil {
		return time.Time{}, err
	}
	t, err := time.Parse(time.RFC3339Nano, tsStr)
	if err != nil {
		t, err = time.Parse(time.RFC3339, tsStr)
	}
	return t, err
}

func (s *sqliteStore) CountUserMessagesAfterSeq(channel string, afterSeq int64) (int, error) {
	var n int
	err := s.db.QueryRow(
		`SELECT COUNT(*) FROM events WHERE channel = ? AND seq > ? AND role = 'user' AND kind = 'message'`,
		channel, afterSeq,
	).Scan(&n)
	return n, err
}

func (s *sqliteStore) UserMessagesAfterSeq(channel string, afterSeq int64, limit int) ([]HistoryEntry, error) {
	if limit <= 0 {
		limit = 60
	}
	if limit > 200 {
		limit = 200
	}
	rows, err := s.db.Query(
		`SELECT seq, id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts
		 FROM events
		 WHERE channel = ? AND seq > ? AND role = 'user' AND kind = 'message'
		 ORDER BY seq ASC LIMIT ?`,
		channel, afterSeq, limit,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return scanSQLiteHistory(rows)
}

func (s *sqliteStore) LatestChannelUserMessageTime(channel string) (time.Time, int64, error) {
	var tsStr string
	var seq int64
	err := s.db.QueryRow(
		`SELECT ts, seq FROM events WHERE channel = ? AND role = 'user' AND kind = 'message' ORDER BY seq DESC LIMIT 1`,
		channel,
	).Scan(&tsStr, &seq)
	if err == sql.ErrNoRows {
		return time.Time{}, 0, nil
	}
	if err != nil {
		return time.Time{}, 0, err
	}
	t, err := time.Parse(time.RFC3339Nano, tsStr)
	if err != nil {
		t, err = time.Parse(time.RFC3339, tsStr)
	}
	return t, seq, err
}

func (s *sqliteStore) EventWindowAroundSeq(centerSeq int64, radius int) ([]HistoryEntry, error) {
	if centerSeq == 0 {
		return nil, nil
	}
	if radius <= 0 {
		radius = 3
	}
	var channel string
	err := s.db.QueryRow(`SELECT channel FROM events WHERE seq = ?`, centerSeq).Scan(&channel)
	if err == sql.ErrNoRows {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}

	beforeRows, err := s.db.Query(
		`SELECT seq, id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts
		 FROM events
		 WHERE channel = ? AND seq < ? AND role IN ('user', 'assistant')
		 ORDER BY seq DESC LIMIT ?`,
		channel, centerSeq, radius,
	)
	if err != nil {
		return nil, err
	}
	before, err := scanSQLiteHistory(beforeRows)
	beforeRows.Close()
	if err != nil {
		return nil, err
	}
	for i, j := 0, len(before)-1; i < j; i, j = i+1, j-1 {
		before[i], before[j] = before[j], before[i]
	}

	afterRows, err := s.db.Query(
		`SELECT seq, id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts
		 FROM events
		 WHERE channel = ? AND seq >= ? AND role IN ('user', 'assistant')
		 ORDER BY seq ASC LIMIT ?`,
		channel, centerSeq, radius+1,
	)
	if err != nil {
		return nil, err
	}
	after, err := scanSQLiteHistory(afterRows)
	afterRows.Close()
	if err != nil {
		return nil, err
	}
	return append(before, after...), nil
}

func (s *sqliteStore) ActiveChatChannelsSince(since time.Time) ([]string, error) {
	rows, err := s.db.Query(
		`SELECT DISTINCT channel FROM events
		 WHERE role = 'user' AND kind = 'message' AND channel != '' AND channel != 'internal' AND ts >= ?`,
		since.UTC().Format(time.RFC3339Nano),
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []string
	for rows.Next() {
		var ch string
		if err := rows.Scan(&ch); err != nil {
			return nil, err
		}
		out = append(out, ch)
	}
	return out, rows.Err()
}

// SQLite mode keeps sticker captions in sticker_captions.json via StickerCaptionCache.
func (s *sqliteStore) LoadStickerCaptions() (map[string]string, error) { return nil, nil }
func (s *sqliteStore) UpsertStickerCaption(_, _ string) error         { return nil }
