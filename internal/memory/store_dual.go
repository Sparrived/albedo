package memory

import (
	"errors"
	"log/slog"
	"time"
)

type seqCapableBackend interface {
	storeBackend
	appendEventWithSeq(e HistoryEntry) (int64, bool, error)
	markWakesFired(ids []string, firedAt time.Time) error
	rescheduleWake(id string, nextDue, firedAt time.Time) error
}

// dualStore mirrors every write to both SQLite and PostgreSQL while serving reads from
// the configured primary backend. Primary assigns event seqs and wakes; secondary receives
// the exact same seq/wake IDs so both databases stay strictly aligned during gradual cutover.
type dualStore struct {
	primary       seqCapableBackend
	secondary     seqCapableBackend
	sqlite        *sqliteStore
	pg            *pgStore
	secondaryName string
	logger        *slog.Logger
}

func newDualStore(sq *sqliteStore, pg *pgStore, readPG bool, logger *slog.Logger) *dualStore {
	if logger == nil {
		logger = slog.Default()
	}
	if readPG {
		return &dualStore{
			primary:       pg,
			secondary:     sq,
			sqlite:        sq,
			pg:            pg,
			secondaryName: "sqlite",
			logger:        logger,
		}
	}
	return &dualStore{
		primary:       sq,
		secondary:     pg,
		sqlite:        sq,
		pg:            pg,
		secondaryName: "postgres",
		logger:        logger,
	}
}

func (d *dualStore) warnSecondary(op string, err error) {
	if err != nil {
		d.logger.Warn("dual store secondary write failed", "secondary", d.secondaryName, "op", op, "err", err)
	}
}

func (d *dualStore) Close() error {
	return errors.Join(d.sqlite.Close(), d.pg.Close())
}

func (d *dualStore) AppendEvent(e HistoryEntry) error {
	seq, inserted, err := d.primary.appendEventWithSeq(e)
	if err != nil {
		return err
	}
	if inserted && seq > 0 {
		e.Seq = seq
		if _, _, serr := d.secondary.appendEventWithSeq(e); serr != nil {
			d.warnSecondary("AppendEvent", serr)
		}
	}
	return nil
}

func (d *dualStore) UpdateEventStickerCaption(eventID, stickerPath, caption string) error {
	err := d.primary.UpdateEventStickerCaption(eventID, stickerPath, caption)
	if err != nil {
		return err
	}
	d.warnSecondary("UpdateEventStickerCaption", d.secondary.UpdateEventStickerCaption(eventID, stickerPath, caption))
	return nil
}

func (d *dualStore) RecentChannelEvents(channel string, limit int) ([]HistoryEntry, error) {
	return d.primary.RecentChannelEvents(channel, limit)
}

func (d *dualStore) ChannelEventsAfterSeq(channel string, afterSeq int64, limit int) ([]HistoryEntry, error) {
	return d.primary.ChannelEventsAfterSeq(channel, afterSeq, limit)
}

func (d *dualStore) SearchHistoryWithMedia(query, channel, actor string, since time.Time, hasMedia bool, limit int) ([]HistoryEntry, error) {
	return d.primary.SearchHistoryWithMedia(query, channel, actor, since, hasMedia, limit)
}

func (d *dualStore) RecentChatSince(since time.Time, limit int) ([]HistoryEntry, error) {
	return d.primary.RecentChatSince(since, limit)
}

func (d *dualStore) GetMeta(key string) (string, error) {
	return d.primary.GetMeta(key)
}

func (d *dualStore) SetMeta(key, val string) error {
	if err := d.primary.SetMeta(key, val); err != nil {
		return err
	}
	d.warnSecondary("SetMeta", d.secondary.SetMeta(key, val))
	return nil
}

func (d *dualStore) ScheduleWake(w Wake) error {
	if err := d.primary.ScheduleWake(w); err != nil {
		return err
	}
	d.warnSecondary("ScheduleWake", d.secondary.ScheduleWake(w))
	return nil
}

func (d *dualStore) CancelWake(id string) (bool, error) {
	ok, err := d.primary.CancelWake(id)
	if err != nil {
		return false, err
	}
	if ok {
		_, serr := d.secondary.CancelWake(id)
		d.warnSecondary("CancelWake", serr)
	}
	return ok, nil
}

func (d *dualStore) ListPendingWakes() ([]Wake, error) {
	return d.primary.ListPendingWakes()
}

func (d *dualStore) ClaimDueWakes(now time.Time) ([]Wake, error) {
	due, err := d.primary.ClaimDueWakes(now)
	if err != nil {
		return nil, err
	}
	if len(due) > 0 {
		var firedIDs []string
		for _, w := range due {
			if !w.NextDueAt.IsZero() {
				d.warnSecondary("ClaimDueWakes.reschedule", d.secondary.rescheduleWake(w.ID, w.NextDueAt, now))
			} else {
				firedIDs = append(firedIDs, w.ID)
			}
		}
		if len(firedIDs) > 0 {
			d.warnSecondary("ClaimDueWakes", d.secondary.markWakesFired(firedIDs, now))
		}
	}
	return due, nil
}

func (d *dualStore) CountWakesSince(since time.Time) (int, error) {
	return d.primary.CountWakesSince(since)
}

func (d *dualStore) SaveJob(j BackgroundJob) error {
	if err := d.primary.SaveJob(j); err != nil {
		return err
	}
	d.warnSecondary("SaveJob", d.secondary.SaveJob(j))
	return nil
}

func (d *dualStore) UpsertFeedItem(item FeedItem) (bool, error) {
	inserted, err := d.primary.UpsertFeedItem(item)
	if err != nil {
		return false, err
	}
	if inserted {
		_, serr := d.secondary.UpsertFeedItem(item)
		d.warnSecondary("UpsertFeedItem", serr)
	}
	return inserted, nil
}

func (d *dualStore) ListFeedItems(onlyUnread bool, limit int) ([]FeedItem, error) {
	return d.primary.ListFeedItems(onlyUnread, limit)
}

func (d *dualStore) MarkFeedRead(ids []string) error {
	if err := d.primary.MarkFeedRead(ids); err != nil {
		return err
	}
	d.warnSecondary("MarkFeedRead", d.secondary.MarkFeedRead(ids))
	return nil
}

func (d *dualStore) CountUnreadFeed() (int, error) {
	return d.primary.CountUnreadFeed()
}

func (d *dualStore) LastActivityTime() (time.Time, error) {
	return d.primary.LastActivityTime()
}

func (d *dualStore) CountUserMessagesAfterSeq(channel string, afterSeq int64) (int, error) {
	return d.primary.CountUserMessagesAfterSeq(channel, afterSeq)
}

func (d *dualStore) UserMessagesAfterSeq(channel string, afterSeq int64, limit int) ([]HistoryEntry, error) {
	return d.primary.UserMessagesAfterSeq(channel, afterSeq, limit)
}

func (d *dualStore) LatestChannelUserMessageTime(channel string) (time.Time, int64, error) {
	return d.primary.LatestChannelUserMessageTime(channel)
}

func (d *dualStore) EventWindowAroundSeq(centerSeq int64, radius int) ([]HistoryEntry, error) {
	return d.primary.EventWindowAroundSeq(centerSeq, radius)
}

func (d *dualStore) ActiveChatChannelsSince(since time.Time) ([]string, error) {
	return d.primary.ActiveChatChannelsSince(since)
}

func (d *dualStore) LoadStickerCaptions() (map[string]string, error) {
	return d.pg.LoadStickerCaptions()
}

func (d *dualStore) UpsertStickerCaption(hash, caption string) error {
	err := d.pg.UpsertStickerCaption(hash, caption)
	if err != nil {
		d.warnSecondary("UpsertStickerCaption", err)
	}
	return err
}

func (d *dualStore) UpsertAuditTurn(t AuditTurn) error {
	if err := d.primary.UpsertAuditTurn(t); err != nil {
		return err
	}
	d.warnSecondary("UpsertAuditTurn", d.secondary.UpsertAuditTurn(t))
	return nil
}

func (d *dualStore) AppendAuditToolCall(c AuditToolCall) error {
	if err := d.primary.AppendAuditToolCall(c); err != nil {
		return err
	}
	d.warnSecondary("AppendAuditToolCall", d.secondary.AppendAuditToolCall(c))
	return nil
}

func (d *dualStore) AppendAuditEvent(e AuditEvent) error {
	if err := d.primary.AppendAuditEvent(e); err != nil {
		return err
	}
	d.warnSecondary("AppendAuditEvent", d.secondary.AppendAuditEvent(e))
	return nil
}

func (d *dualStore) QueryAuditTurns(f AuditTurnFilter) ([]AuditTurn, error) {
	return d.primary.QueryAuditTurns(f)
}

func (d *dualStore) QueryAuditToolCalls(f AuditToolCallFilter) ([]AuditToolCall, error) {
	return d.primary.QueryAuditToolCalls(f)
}

func (d *dualStore) QueryAuditEvents(f AuditEventFilter) ([]AuditEvent, error) {
	return d.primary.QueryAuditEvents(f)
}

func (d *dualStore) GetAuditTrace(traceID string) (*AuditTrace, error) {
	return d.primary.GetAuditTrace(traceID)
}

func (d *dualStore) AuditStats(since time.Time) (AuditStats, error) {
	return d.primary.AuditStats(since)
}

func (d *dualStore) PruneAuditBefore(cutoff time.Time) (int64, error) {
	n, err := d.primary.PruneAuditBefore(cutoff)
	if err != nil {
		return 0, err
	}
	_, serr := d.secondary.PruneAuditBefore(cutoff)
	d.warnSecondary("PruneAuditBefore", serr)
	return n, nil
}
