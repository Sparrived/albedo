package memory

import (
	"database/sql"
	"encoding/json"
	"fmt"
	"log/slog"
	"strings"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

// HistoryEntry is one persisted message or event in the passive memory store.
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

// HistorySearchOptions configures archived event search across SQLite and Postgres backends.
type HistorySearchOptions struct {
	Query    string
	Channel  string
	Actor    string
	Since    time.Time // inclusive lower bound (ts >= Since)
	Until    time.Time // exclusive upper bound (ts < Until)
	HasMedia bool
	Limit    int
}

// Wake represents a self-scheduled future wake-up stored in the passive memory store.
// When RecurRule is non-empty, ClaimDueWakes atomically advances DueAt to the next future
// occurrence while keeping Status="pending", eliminating single-point chain drops.
type Wake struct {
	ID        string
	DueAt     time.Time
	Channel   string
	Note      string
	Status    string // "pending" | "fired" | "cancelled"
	CreatedAt time.Time
	FiredAt   time.Time
	RecurRule string    // optional: daily@HH:MM,... | every:2h | 5-field cron
	ExecCmd   string    // optional: shell command run automatically when due
	ExecMode  string    // "" | "attach" | "direct_card"
	NextDueAt time.Time // populated by ClaimDueWakes when recurring wake was rescheduled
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

// StoreOptions controls which storage backend(s) back a memory.Store.
type StoreOptions struct {
	Backend           string // "sqlite" (default) | "dual" | "postgres"
	ReadBackend       string // in "dual" mode: "sqlite" (default) | "postgres"
	PostgresDSN       string
	MaxConns          int32
	ConnectTimeoutSec int
	QueryTimeoutSec   int
	Location          *time.Location // local timezone used to evaluate recurring wake rules
	Logger            *slog.Logger
}

type storeBackend interface {
	Close() error
	AppendEvent(e HistoryEntry) error
	UpdateEventStickerCaption(eventID, stickerPath, caption string) error
	RecentChannelEvents(channel string, limit int) ([]HistoryEntry, error)
	ChannelEventsAfterSeq(channel string, afterSeq int64, limit int) ([]HistoryEntry, error)
	SearchHistoryWithOptions(opts HistorySearchOptions) ([]HistoryEntry, error)
	RecentChatSince(since time.Time, limit int) ([]HistoryEntry, error)
	GetMeta(key string) (string, error)
	SetMeta(key, val string) error
	ScheduleWake(w Wake) error
	CancelWake(id string) (bool, error)
	ListPendingWakes() ([]Wake, error)
	ClaimDueWakes(now time.Time) ([]Wake, error)
	CountWakesSince(since time.Time) (int, error)
	SaveJob(j BackgroundJob) error
	UpsertFeedItem(item FeedItem) (bool, error)
	ListFeedItems(onlyUnread bool, limit int) ([]FeedItem, error)
	MarkFeedRead(ids []string) error
	CountUnreadFeed() (int, error)
	LastActivityTime() (time.Time, error)
	CountUserMessagesAfterSeq(channel string, afterSeq int64) (int, error)
	UserMessagesAfterSeq(channel string, afterSeq int64, limit int) ([]HistoryEntry, error)
	LatestChannelUserMessageTime(channel string) (time.Time, int64, error)
	EventWindowAroundSeq(centerSeq int64, radius int) ([]HistoryEntry, error)
	ActiveChatChannelsSince(since time.Time) ([]string, error)
	LoadStickerCaptions() (map[string]string, error)
	UpsertStickerCaption(hash, caption string) error
	UpsertAuditTurn(t AuditTurn) error
	AppendAuditToolCall(c AuditToolCall) error
	AppendAuditEvent(e AuditEvent) error
	QueryAuditTurns(f AuditTurnFilter) ([]AuditTurn, error)
	QueryAuditToolCalls(f AuditToolCallFilter) ([]AuditToolCall, error)
	QueryAuditEvents(f AuditEventFilter) ([]AuditEvent, error)
	GetAuditTrace(traceID string) (*AuditTrace, error)
	AuditStats(since time.Time) (AuditStats, error)
	PruneAuditBefore(cutoff time.Time) (int64, error)
}

// Store owns passive memory & runtime state persistence (events, wakes, jobs, feeds, kv, sticker captions),
// backed by SQLite, PostgreSQL, or a dual-write transition wrapper.
type Store struct {
	backend      storeBackend
	sqlite       *sqliteStore
	pg           *pgStore
	mode         string // "sqlite" | "dual" | "postgres"
	readMode     string // "sqlite" | "postgres"
	queryTimeout time.Duration
}

// OpenStore opens or creates state.db under dataDir using the default SQLite backend.
func OpenStore(dataDir string) (*Store, error) {
	return OpenStoreWithOptions(dataDir, StoreOptions{Backend: "sqlite"})
}

// OpenStoreWithOptions opens a memory Store configured for SQLite, PostgreSQL, or dual-write mode.
func OpenStoreWithOptions(dataDir string, opts StoreOptions) (*Store, error) {
	mode := strings.ToLower(strings.TrimSpace(opts.Backend))
	if mode == "" {
		mode = "sqlite"
	}
	readMode := strings.ToLower(strings.TrimSpace(opts.ReadBackend))
	if readMode == "" {
		if mode == "postgres" {
			readMode = "postgres"
		} else {
			readMode = "sqlite"
		}
	}
	queryTimeout := time.Duration(opts.QueryTimeoutSec) * time.Second
	if queryTimeout <= 0 {
		queryTimeout = 5 * time.Second
	}
	logger := opts.Logger
	if logger == nil {
		logger = slog.Default()
	}

	loc := opts.Location
	if loc == nil {
		loc = time.UTC
	}

	switch mode {
	case "sqlite":
		sq, err := openSQLiteStore(dataDir, loc)
		if err != nil {
			return nil, err
		}
		return &Store{
			backend:      sq,
			sqlite:       sq,
			mode:         "sqlite",
			readMode:     "sqlite",
			queryTimeout: queryTimeout,
		}, nil

	case "postgres":
		pg, err := openPGStore(opts, loc)
		if err != nil {
			return nil, err
		}
		return &Store{
			backend:      pg,
			pg:           pg,
			mode:         "postgres",
			readMode:     "postgres",
			queryTimeout: queryTimeout,
		}, nil

	case "dual":
		sq, err := openSQLiteStore(dataDir, loc)
		if err != nil {
			return nil, err
		}
		pg, err := openPGStore(opts, loc)
		if err != nil {
			_ = sq.Close()
			return nil, err
		}
		dual := newDualStore(sq, pg, readMode == "postgres", logger)
		return &Store{
			backend:      dual,
			sqlite:       sq,
			pg:           pg,
			mode:         "dual",
			readMode:     readMode,
			queryTimeout: queryTimeout,
		}, nil

	default:
		return nil, fmt.Errorf("unsupported storage backend %q", mode)
	}
}

// SetLocation sets the timezone used to evaluate recurring wake rules.
func (s *Store) SetLocation(loc *time.Location) {
	if s == nil || loc == nil {
		return
	}
	if s.sqlite != nil {
		s.sqlite.loc = loc
	}
	if s.pg != nil {
		s.pg.loc = loc
	}
}

// Close closes all active backend connections.
func (s *Store) Close() error {
	if s == nil || s.backend == nil {
		return nil
	}
	return s.backend.Close()
}

// DB exposes the underlying SQLite handle when SQLite is enabled (nil in pure postgres mode).
func (s *Store) DB() *sql.DB {
	if s == nil || s.sqlite == nil {
		return nil
	}
	return s.sqlite.db
}

// PGPool exposes the underlying PostgreSQL connection pool when PostgreSQL is enabled (nil in pure sqlite mode).
func (s *Store) PGPool() *pgxpool.Pool {
	if s == nil || s.pg == nil {
		return nil
	}
	return s.pg.pool
}

// Backend returns the configured storage backend mode ("sqlite", "dual", or "postgres").
func (s *Store) Backend() string {
	if s == nil || s.mode == "" {
		return "sqlite"
	}
	return s.mode
}

// ReadBackend returns the active read backend ("sqlite" or "postgres").
func (s *Store) ReadBackend() string {
	if s == nil || s.readMode == "" {
		return "sqlite"
	}
	return s.readMode
}

// QueryTimeout returns the configured per-query timeout duration.
func (s *Store) QueryTimeout() time.Duration {
	if s == nil || s.queryTimeout <= 0 {
		return 5 * time.Second
	}
	return s.queryTimeout
}

// AppendEvent inserts an event idempotently (duplicates by id are ignored).
func (s *Store) AppendEvent(e HistoryEntry) error {
	if s == nil || s.backend == nil {
		return nil
	}
	return s.backend.AppendEvent(e)
}

// UpdateEventStickerCaption backfills the caption of a persisted sticker attachment once
// the background vision worker finishes describing it.
func (s *Store) UpdateEventStickerCaption(eventID, stickerPath, caption string) error {
	if s == nil || s.backend == nil {
		return nil
	}
	return s.backend.UpdateEventStickerCaption(eventID, stickerPath, caption)
}

// RecentChannelEvents returns the latest N events in chronological order for one channel.
func (s *Store) RecentChannelEvents(channel string, limit int) ([]HistoryEntry, error) {
	return s.backend.RecentChannelEvents(channel, limit)
}

// ChannelEventsAfterSeq returns up to limit events for one channel strictly after afterSeq in chronological order.
func (s *Store) ChannelEventsAfterSeq(channel string, afterSeq int64, limit int) ([]HistoryEntry, error) {
	return s.backend.ChannelEventsAfterSeq(channel, afterSeq, limit)
}

// SearchHistory searches events by keyword and optional channel.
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
	return s.SearchHistoryWithOptions(HistorySearchOptions{
		Query:    query,
		Channel:  channel,
		Actor:    actor,
		Since:    since,
		HasMedia: hasMedia,
		Limit:    limit,
	})
}

// SearchHistoryWithOptions searches archived events with optional AND/OR keywords, channel,
// actor, [Since, Until) time bounds, and media filters.
func (s *Store) SearchHistoryWithOptions(opts HistorySearchOptions) ([]HistoryEntry, error) {
	return s.backend.SearchHistoryWithOptions(opts)
}

// parseHistoryQueryGroups parses search keywords into AND-of-OR groups:
// whitespace separates AND groups, while '|' or '｜' separates OR alternatives
// (ignoring whitespace directly adjacent to '|').
func parseHistoryQueryGroups(query string) [][]string {
	q := strings.ReplaceAll(strings.TrimSpace(query), "｜", "|")
	if q == "" {
		return nil
	}
	var norm strings.Builder
	norm.Grow(len(q))
	runes := []rune(q)
	for i := 0; i < len(runes); i++ {
		if runes[i] == '|' {
			s := strings.TrimRight(norm.String(), " \t\r\n")
			norm.Reset()
			norm.WriteString(s)
			norm.WriteRune('|')
			for i+1 < len(runes) && (runes[i+1] == ' ' || runes[i+1] == '\t' || runes[i+1] == '\r' || runes[i+1] == '\n') {
				i++
			}
			continue
		}
		norm.WriteRune(runes[i])
	}
	var groups [][]string
	for _, field := range strings.Fields(norm.String()) {
		var alts []string
		seen := make(map[string]bool)
		for _, part := range strings.Split(field, "|") {
			p := strings.TrimSpace(part)
			if p == "" || seen[p] {
				continue
			}
			seen[p] = true
			alts = append(alts, p)
		}
		if len(alts) > 0 {
			groups = append(groups, alts)
		}
	}
	return groups
}

// RecentChatSince returns up to limit real user/assistant chat events since the given time,
// ordered chronologically for daily silent memory consolidation.
func (s *Store) RecentChatSince(since time.Time, limit int) ([]HistoryEntry, error) {
	return s.backend.RecentChatSince(since, limit)
}

// GetMeta reads a small persistent state value from the kv table.
func (s *Store) GetMeta(key string) (string, error) {
	return s.backend.GetMeta(key)
}

// SetMeta writes a persistent state value into the kv table.
func (s *Store) SetMeta(key, val string) error {
	return s.backend.SetMeta(key, val)
}

// ScheduleWake stores a new pending wake-up.
func (s *Store) ScheduleWake(w Wake) error {
	return s.backend.ScheduleWake(w)
}

// CancelWake marks a pending wake as cancelled.
func (s *Store) CancelWake(id string) (bool, error) {
	return s.backend.CancelWake(id)
}

// ListPendingWakes returns all pending wakes ordered by due_at ascending.
func (s *Store) ListPendingWakes() ([]Wake, error) {
	return s.backend.ListPendingWakes()
}

// ClaimDueWakes atomically finds all pending wakes due at or before now and marks them fired.
func (s *Store) ClaimDueWakes(now time.Time) ([]Wake, error) {
	return s.backend.ClaimDueWakes(now)
}

// CountWakesSince counts wakes created since the given timestamp (for daily budget guard).
func (s *Store) CountWakesSince(since time.Time) (int, error) {
	return s.backend.CountWakesSince(since)
}

// SaveJob upserts a background job record.
func (s *Store) SaveJob(j BackgroundJob) error {
	return s.backend.SaveJob(j)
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
	return s.backend.UpsertFeedItem(item)
}

// ListFeedItems returns unread or recent feed items ordered newest first.
func (s *Store) ListFeedItems(onlyUnread bool, limit int) ([]FeedItem, error) {
	return s.backend.ListFeedItems(onlyUnread, limit)
}

// MarkFeedRead marks the specified feed item IDs as read.
func (s *Store) MarkFeedRead(ids []string) error {
	return s.backend.MarkFeedRead(ids)
}

// CountUnreadFeed returns how many unread world feed items are waiting on the desk.
func (s *Store) CountUnreadFeed() (int, error) {
	return s.backend.CountUnreadFeed()
}

// LastActivityTime returns the timestamp of the being's own most recent activity
// (an outgoing reply, a self-wake / wander turn, or a completed background job).
// Bystander group messages that did not involve the being do not reset idle wander.
func (s *Store) LastActivityTime() (time.Time, error) {
	return s.backend.LastActivityTime()
}

// CountUserMessagesAfterSeq counts persisted user chat messages in channel with seq > afterSeq.
func (s *Store) CountUserMessagesAfterSeq(channel string, afterSeq int64) (int, error) {
	return s.backend.CountUserMessagesAfterSeq(channel, afterSeq)
}

// UserMessagesAfterSeq returns chronological user chat messages in channel with seq > afterSeq.
func (s *Store) UserMessagesAfterSeq(channel string, afterSeq int64, limit int) ([]HistoryEntry, error) {
	return s.backend.UserMessagesAfterSeq(channel, afterSeq, limit)
}

// LatestChannelUserMessageTime returns the timestamp and seq of the latest user message in channel.
func (s *Store) LatestChannelUserMessageTime(channel string) (time.Time, int64, error) {
	return s.backend.LatestChannelUserMessageTime(channel)
}

// EventWindowAroundSeq reconstructs a chronological window (±radius rows in the same channel)
// centered on centerSeq, suitable for lightweight evidence inspection without duplicating text.
func (s *Store) EventWindowAroundSeq(centerSeq int64, radius int) ([]HistoryEntry, error) {
	return s.backend.EventWindowAroundSeq(centerSeq, radius)
}

// ActiveChatChannelsSince returns distinct non-internal chat channels active since the given time.
func (s *Store) ActiveChatChannelsSince(since time.Time) ([]string, error) {
	return s.backend.ActiveChatChannelsSince(since)
}

// LoadStickerCaptions loads persisted sticker captions from the DB backend (nil in pure sqlite mode).
func (s *Store) LoadStickerCaptions() (map[string]string, error) {
	if s == nil || s.backend == nil {
		return nil, nil
	}
	return s.backend.LoadStickerCaptions()
}

// UpsertStickerCaption persists one sticker caption into the DB backend (no-op in pure sqlite mode).
func (s *Store) UpsertStickerCaption(hash, caption string) error {
	if s == nil || s.backend == nil {
		return nil
	}
	return s.backend.UpsertStickerCaption(hash, caption)
}

func normalizeMediaJSON(raw string) string {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return "[]"
	}
	if !json.Valid([]byte(trimmed)) {
		return "[]"
	}
	return trimmed
}

func updateStickerCaptionInMediaJSON(raw, stickerPath, caption string) (string, bool, error) {
	var items []map[string]any
	if err := json.Unmarshal([]byte(raw), &items); err != nil || len(items) == 0 {
		return "", false, nil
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
		return "", false, nil
	}
	updated, err := json.Marshal(items)
	if err != nil {
		return "", false, err
	}
	return string(updated), true, nil
}
