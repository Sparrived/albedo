package memory

import (
	"database/sql"
	"encoding/json"
	"fmt"
	"path/filepath"
	"strings"
	"time"

	_ "modernc.org/sqlite"
)

// HistoryEntry is one persisted message or event in state.db.
type HistoryEntry struct {
	Seq       int64
	ID        string
	Source    string
	Channel   string
	Role      string // "user" | "assistant" | "system" | "event"
	ActorID   string
	ActorName string
	Kind      string
	Content   string
	MediaJSON string
	Timestamp time.Time
}

// Wake represents a self-scheduled future wake-up stored in SQLite.
type Wake struct {
	ID        string
	DueAt     time.Time
	Channel   string
	Note      string
	Status    string // "pending" | "fired" | "cancelled"
	CreatedAt time.Time
}

// BackgroundJob tracks an async shell command or generation job.
type BackgroundJob struct {
	ID        string
	Command   string
	Channel   string
	Status    string // "running" | "done" | "failed"
	Output    string
	StartedAt time.Time
	EndedAt   time.Time
}

// FeedItem is one entry fetched from the being's subscribed RSS/Atom feeds.
type FeedItem struct {
	ID          string
	Source      string
	Title       string
	Link        string
	Summary     string
	PublishedAt time.Time
	FetchedAt   time.Time
	Seen        bool
}

// Store owns the single-file SQLite state database (history FTS5 + wakes + jobs).
type Store struct {
	db *sql.DB
}

// OpenStore opens or creates state.db under dataDir and initializes the schema.
func OpenStore(dataDir string) (*Store, error) {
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
	fired_at   TEXT NOT NULL DEFAULT ''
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
`
	if _, err := db.Exec(schema); err != nil {
		_ = db.Close()
		return nil, fmt.Errorf("init schema: %w", err)
	}
	return &Store{db: db}, nil
}

// Close closes the SQLite handle.
func (s *Store) Close() error {
	if s == nil || s.db == nil {
		return nil
	}
	return s.db.Close()
}

// DB exposes the underlying SQLite handle so auxiliary stores (such as meme learning)
// can share state.db and its single-writer connection pool cleanly.
func (s *Store) DB() *sql.DB {
	if s == nil {
		return nil
	}
	return s.db
}

// AppendEvent inserts an event idempotently (duplicates by id are ignored).
func (s *Store) AppendEvent(e HistoryEntry) error {
	media := e.MediaJSON
	if strings.TrimSpace(media) == "" {
		media = "[]"
	}
	ts := e.Timestamp.UTC().Format(time.RFC3339Nano)
	_, err := s.db.Exec(
		`INSERT OR IGNORE INTO events (id, source, channel, role, actor_id, actor_name, kind, content, media_json, ts)
		 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		e.ID, e.Source, e.Channel, e.Role, e.ActorID, e.ActorName, e.Kind, e.Content, media, ts,
	)
	return err
}

// UpdateEventStickerCaption backfills the caption of a persisted sticker attachment once
// the background vision worker finishes describing it.
func (s *Store) UpdateEventStickerCaption(eventID, stickerPath, caption string) error {
	if s == nil || s.db == nil || strings.TrimSpace(eventID) == "" || strings.TrimSpace(caption) == "" {
		return nil
	}
	var raw string
	if err := s.db.QueryRow(`SELECT media_json FROM events WHERE id = ?`, eventID).Scan(&raw); err != nil {
		return err
	}
	var items []map[string]any
	if err := json.Unmarshal([]byte(raw), &items); err != nil || len(items) == 0 {
		return nil
	}
	changed := false
	for i := range items {
		k, _ := items[i]["kind"].(string)
		p, _ := items[i]["path"].(string)
		if k == "sticker" && p == stickerPath {
			items[i]["caption"] = caption
			changed = true
		}
	}
	if !changed {
		return nil
	}
	updated, err := json.Marshal(items)
	if err != nil {
		return err
	}
	_, err = s.db.Exec(`UPDATE events SET media_json = ? WHERE id = ?`, string(updated), eventID)
	return err
}

// RecentChannelEvents returns the latest N events in chronological order for one channel.
func (s *Store) RecentChannelEvents(channel string, limit int) ([]HistoryEntry, error) {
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
	items, err := scanHistory(rows)
	if err != nil {
		return nil, err
	}
	// Reverse to chronological order.
	for i, j := 0, len(items)-1; i < j; i, j = i+1, j-1 {
		items[i], items[j] = items[j], items[i]
	}
	return items, nil
}

// ChannelEventsAfterSeq returns up to limit events for one channel strictly after afterSeq in chronological order.
func (s *Store) ChannelEventsAfterSeq(channel string, afterSeq int64, limit int) ([]HistoryEntry, error) {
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
	return scanHistory(rows)
}

// SearchHistory searches events using FTS5 first, falling back to LIKE for CJK substrings.
func (s *Store) SearchHistory(query, channel string, limit int) ([]HistoryEntry, error) {
	return s.SearchHistoryFiltered(query, channel, "", time.Time{}, limit)
}

// SearchHistoryFiltered searches archived events with optional keyword(s), channel, actor, and start time filters.
func (s *Store) SearchHistoryFiltered(query, channel, actor string, since time.Time, limit int) ([]HistoryEntry, error) {
	return s.SearchHistoryWithMedia(query, channel, actor, since, false, limit)
}

// SearchHistoryWithMedia searches archived events with optional keyword(s), channel, actor,
// start time, and hasMedia filters.
func (s *Store) SearchHistoryWithMedia(query, channel, actor string, since time.Time, hasMedia bool, limit int) ([]HistoryEntry, error) {
	query = strings.TrimSpace(query)
	channel = strings.TrimSpace(channel)
	actor = strings.TrimSpace(actor)
	if query == "" && channel == "" && actor == "" && since.IsZero() && !hasMedia {
		return nil, nil
	}
	if limit <= 0 || limit > 50 {
		limit = 20
	}

	// Try FTS5 first when there is a plain query without extra actor/time/media filters.
	if query != "" && actor == "" && since.IsZero() && !hasMedia && !strings.Contains(query, " ") {
		ftsQuery := `"` + strings.ReplaceAll(query, `"`, `""`) + `"`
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
			items, serr := scanHistory(rows)
			rows.Close()
			if serr == nil && len(items) > 0 {
				return items, nil
			}
		}
	}

	// Flexible SQL fallback supporting multi-term CJK substrings + actor/channel/since/media filters.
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
	if !since.IsZero() {
		conds = append(conds, "ts >= ?")
		args = append(args, since.UTC().Format(time.RFC3339Nano))
	}
	if hasMedia {
		conds = append(conds, "media_json NOT IN ('', '[]', 'null')")
	}
	for _, tok := range strings.Fields(query) {
		like := "%" + tok + "%"
		conds = append(conds, "(content LIKE ? OR actor_name LIKE ? OR media_json LIKE ?)")
		args = append(args, like, like, like)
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
	return scanHistory(rows)
}

// RecentChatSince returns up to limit real user/assistant chat events since the given time,
// ordered chronologically for daily silent memory consolidation.
func (s *Store) RecentChatSince(since time.Time, limit int) ([]HistoryEntry, error) {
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
	items, err := scanHistory(rows)
	if err != nil {
		return nil, err
	}
	for i, j := 0, len(items)-1; i < j; i, j = i+1, j-1 {
		items[i], items[j] = items[j], items[i]
	}
	return items, nil
}

// GetMeta reads a small persistent state value from the kv table.
func (s *Store) GetMeta(key string) (string, error) {
	var v string
	err := s.db.QueryRow(`SELECT v FROM kv WHERE k = ?`, key).Scan(&v)
	if err == sql.ErrNoRows {
		return "", nil
	}
	return v, err
}

// SetMeta writes a persistent state value into the kv table.
func (s *Store) SetMeta(key, val string) error {
	_, err := s.db.Exec(`INSERT INTO kv (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v`, key, val)
	return err
}

func scanHistory(rows *sql.Rows) ([]HistoryEntry, error) {
	var out []HistoryEntry
	for rows.Next() {
		var h HistoryEntry
		var tsStr string
		if err := rows.Scan(&h.Seq, &h.ID, &h.Source, &h.Channel, &h.Role, &h.ActorID, &h.ActorName, &h.Kind, &h.Content, &h.MediaJSON, &tsStr); err != nil {
			return nil, err
		}
		h.Timestamp, _ = time.Parse(time.RFC3339Nano, tsStr)
		out = append(out, h)
	}
	return out, rows.Err()
}

// ScheduleWake stores a new pending wake-up.
func (s *Store) ScheduleWake(w Wake) error {
	if w.Status == "" {
		w.Status = "pending"
	}
	if w.CreatedAt.IsZero() {
		w.CreatedAt = time.Now().UTC()
	}
	_, err := s.db.Exec(
		`INSERT INTO wakes (id, due_at, channel, note, status, created_at) VALUES (?, ?, ?, ?, ?, ?)`,
		w.ID, w.DueAt.UTC().Format(time.RFC3339Nano), w.Channel, w.Note, w.Status, w.CreatedAt.UTC().Format(time.RFC3339Nano),
	)
	return err
}

// CancelWake marks a pending wake as cancelled.
func (s *Store) CancelWake(id string) (bool, error) {
	res, err := s.db.Exec(`UPDATE wakes SET status = 'cancelled' WHERE id = ? AND status = 'pending'`, id)
	if err != nil {
		return false, err
	}
	n, _ := res.RowsAffected()
	return n > 0, nil
}

// ListPendingWakes returns all pending wakes ordered by due_at ascending.
func (s *Store) ListPendingWakes() ([]Wake, error) {
	rows, err := s.db.Query(
		`SELECT id, due_at, channel, note, status, created_at FROM wakes WHERE status = 'pending' ORDER BY due_at ASC`,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []Wake
	for rows.Next() {
		var w Wake
		var dueStr, createdStr string
		if err := rows.Scan(&w.ID, &dueStr, &w.Channel, &w.Note, &w.Status, &createdStr); err != nil {
			return nil, err
		}
		w.DueAt, _ = time.Parse(time.RFC3339Nano, dueStr)
		w.CreatedAt, _ = time.Parse(time.RFC3339Nano, createdStr)
		out = append(out, w)
	}
	return out, rows.Err()
}

// ClaimDueWakes atomically finds all pending wakes due at or before now and marks them fired.
func (s *Store) ClaimDueWakes(now time.Time) ([]Wake, error) {
	nowStr := now.UTC().Format(time.RFC3339Nano)
	tx, err := s.db.Begin()
	if err != nil {
		return nil, err
	}
	defer tx.Rollback()

	rows, err := tx.Query(
		`SELECT id, due_at, channel, note, status, created_at FROM wakes WHERE status = 'pending' AND due_at <= ? ORDER BY due_at ASC`,
		nowStr,
	)
	if err != nil {
		return nil, err
	}
	var due []Wake
	for rows.Next() {
		var w Wake
		var dueStr, createdStr string
		if err := rows.Scan(&w.ID, &dueStr, &w.Channel, &w.Note, &w.Status, &createdStr); err != nil {
			rows.Close()
			return nil, err
		}
		w.DueAt, _ = time.Parse(time.RFC3339Nano, dueStr)
		w.CreatedAt, _ = time.Parse(time.RFC3339Nano, createdStr)
		due = append(due, w)
	}
	rows.Close()

	for _, w := range due {
		if _, err := tx.Exec(`UPDATE wakes SET status = 'fired', fired_at = ? WHERE id = ?`, nowStr, w.ID); err != nil {
			return nil, err
		}
	}
	if err := tx.Commit(); err != nil {
		return nil, err
	}
	return due, nil
}

// CountWakesSince counts wakes created since the given timestamp (for daily budget guard).
func (s *Store) CountWakesSince(since time.Time) (int, error) {
	var n int
	err := s.db.QueryRow(
		`SELECT COUNT(*) FROM wakes WHERE created_at >= ? AND status != 'cancelled'`,
		since.UTC().Format(time.RFC3339Nano),
	).Scan(&n)
	return n, err
}

// SaveJob upserts a background job record.
func (s *Store) SaveJob(j BackgroundJob) error {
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

// EncodeMedia serializes media attachment descriptors to compact JSON.
func EncodeMedia(v any) string {
	if v == nil {
		return "[]"
	}
	b, err := json.Marshal(v)
	if err != nil {
		return "[]"
	}
	return string(b)
}

// UpsertFeedItem inserts a feed item if unseen by ID. Returns true when newly inserted.
func (s *Store) UpsertFeedItem(item FeedItem) (bool, error) {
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

// ListFeedItems returns unread or recent feed items ordered newest first.
func (s *Store) ListFeedItems(onlyUnread bool, limit int) ([]FeedItem, error) {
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
			it.PublishedAt, _ = time.Parse(time.RFC3339, pubStr)
		}
		it.FetchedAt, _ = time.Parse(time.RFC3339Nano, fetchStr)
		it.Seen = seenInt != 0
		out = append(out, it)
	}
	return out, rows.Err()
}

// MarkFeedRead marks the specified feed item IDs as read.
func (s *Store) MarkFeedRead(ids []string) error {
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

// CountUnreadFeed returns how many unread world feed items are waiting on the desk.
func (s *Store) CountUnreadFeed() (int, error) {
	var n int
	err := s.db.QueryRow(`SELECT COUNT(*) FROM feed_items WHERE seen = 0`).Scan(&n)
	return n, err
}

// LastActivityTime returns the timestamp of the being's own most recent activity
// (an outgoing reply, a self-wake / wander turn, or a completed background job).
// Bystander group messages that did not involve the being do not reset idle wander.
func (s *Store) LastActivityTime() (time.Time, error) {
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

// CountUserMessagesAfterSeq counts persisted user chat messages in channel with seq > afterSeq.
func (s *Store) CountUserMessagesAfterSeq(channel string, afterSeq int64) (int, error) {
	var n int
	err := s.db.QueryRow(
		`SELECT COUNT(*) FROM events WHERE channel = ? AND seq > ? AND role = 'user' AND kind = 'message'`,
		channel, afterSeq,
	).Scan(&n)
	return n, err
}

// UserMessagesAfterSeq returns chronological user chat messages in channel with seq > afterSeq.
func (s *Store) UserMessagesAfterSeq(channel string, afterSeq int64, limit int) ([]HistoryEntry, error) {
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
	return scanHistory(rows)
}

// LatestChannelUserMessageTime returns the timestamp and seq of the latest user message in channel.
func (s *Store) LatestChannelUserMessageTime(channel string) (time.Time, int64, error) {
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

// EventWindowAroundSeq reconstructs a chronological window (±radius rows in the same channel)
// centered on centerSeq, suitable for lightweight evidence inspection without duplicating text.
func (s *Store) EventWindowAroundSeq(centerSeq int64, radius int) ([]HistoryEntry, error) {
	if centerSeq <= 0 {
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
	before, err := scanHistory(beforeRows)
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
	after, err := scanHistory(afterRows)
	afterRows.Close()
	if err != nil {
		return nil, err
	}
	return append(before, after...), nil
}

// ActiveChatChannelsSince returns distinct non-internal chat channels active since the given time.
func (s *Store) ActiveChatChannelsSince(since time.Time) ([]string, error) {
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
