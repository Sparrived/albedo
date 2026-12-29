package core

import (
	"context"
	"fmt"
	"strconv"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/channel"
	"github.com/Sparrived/albedo/internal/memory"
)

const (
	recurringMisfireWindow  = 15 * time.Minute
	attachExecOutputLimit   = 8000
	directCardAlertThreshold = 3
)

// DeliverBriefing sends a structured Briefing (bespoke card PNG + link-bearing forward message)
// to targetChannel and persists a lossless numbered Title+URL summary into events history so
// the being always knows exactly what was delivered.
func (b *Being) DeliverBriefing(
	ctx context.Context,
	targetChannel string,
	briefing *channel.Briefing,
	replyToID string,
	mentionIDs []string,
	taskID string,
) (string, error) {
	if briefing == nil {
		return "", fmt.Errorf("briefing is nil")
	}
	norm := briefing.Normalize()
	if len(norm.Items) == 0 {
		return "", fmt.Errorf("briefing has no items")
	}
	target := strings.TrimSpace(targetChannel)
	if target == "" || target == "internal" {
		return "", fmt.Errorf("invalid target channel %q for briefing", targetChannel)
	}
	ch, ok := b.ChannelFor(target)
	if !ok {
		return "", fmt.Errorf("channel adapter not found for %s", target)
	}
	msgID, err := ch.Send(ctx, channel.OutgoingMessage{
		Channel:    target,
		ReplyToID:  strings.TrimSpace(replyToID),
		MentionIDs: mentionIDs,
		Briefing:   &norm,
	})
	if err != nil {
		return "", err
	}

	nowUTC := time.Now().UTC()
	nowLocal := nowUTC.In(b.Config.Location())
	summary := norm.FormatHistorySummary(nowLocal, taskID)
	if b.Store != nil {
		if aerr := b.Store.AppendEvent(memory.HistoryEntry{
			ID:        fmt.Sprintf("brief-%d", nowUTC.UnixNano()),
			Source:    ch.Name(),
			Channel:   target,
			Role:      "assistant",
			ActorID:   "self",
			ActorName: b.Config.Name,
			Kind:      "briefing",
			Content:   summary,
			Timestamp: nowUTC,
		}); aerr != nil {
			b.Logger.Warn("persist outgoing briefing event failed", "channel", target, "err", aerr)
		}
	}
	return msgID, nil
}

// handleDueWake routes a claimed due wake either to normal LLM wake_due delivery,
// pre-exec attach delivery, or zero-LLM direct_card briefing delivery.
func (b *Being) handleDueWake(ctx context.Context, w memory.Wake, nowUTC time.Time) {
	ch := strings.TrimSpace(w.Channel)
	if ch == "" {
		ch = "internal"
	}

	// Job retry wakes keep their exact legacy semantics.
	if _, direct, baseID, isJobRetry := parseJobDoneRetryID(w.ID); isJobRetry {
		b.RecordAuditEventDetail(memory.AuditEvent{
			Category:  "job",
			Action:    "job_retry_fired",
			Channel:   ch,
			Target:    w.ID,
			Status:    "ok",
			Summary:   "job_done retry wake fired: " + baseID,
			Timestamp: nowUTC,
		}, map[string]any{"base_id": baseID, "direct": direct})
		b.Submit(Event{
			ID:          w.ID,
			Source:      "job",
			Channel:     ch,
			Actor:       Actor{ID: "system", Name: inferJobRetryActorName(baseID)},
			Kind:        "job_done",
			Content:     w.Note,
			DirectReply: direct,
			Timestamp:   nowUTC,
		})
		return
	}

	// Misfire protection for recurring wakes: if downtime skipped past a slot by more than
	// recurringMisfireWindow, skip the stale slot instead of burst-firing old digests.
	if strings.TrimSpace(w.RecurRule) != "" && !w.DueAt.IsZero() && nowUTC.Sub(w.DueAt) > recurringMisfireWindow {
		b.Logger.Info("skipping stale recurring wake misfire", "id", w.ID, "channel", ch, "due_at", w.DueAt.Format(time.RFC3339), "next_due_at", w.NextDueAt.Format(time.RFC3339))
		b.RecordAuditEventDetail(memory.AuditEvent{
			Category:  "wake",
			Action:    "wake_misfire_skipped",
			Channel:   ch,
			Target:    w.ID,
			Status:    "skipped",
			Summary:   fmt.Sprintf("skipped stale recurring slot %s (late by %s)", w.DueAt.In(b.Config.Location()).Format("01-02 15:04"), nowUTC.Sub(w.DueAt).Round(time.Second)),
			Timestamp: nowUTC,
		}, map[string]any{
			"due_at":      w.DueAt.Format(time.RFC3339),
			"next_due_at": w.NextDueAt.Format(time.RFC3339),
			"recur_rule":  w.RecurRule,
		})
		return
	}

	// Pre-execution command attached to this wake: run asynchronously so slow scripts never stall the ticker.
	if strings.TrimSpace(w.ExecCmd) != "" {
		go b.executeScheduledWakeCommand(ctx, w, ch, nowUTC)
		return
	}

	// Plain wake_due -> wake the being directly.
	detail := map[string]any{"due_at": w.DueAt.Format(time.RFC3339)}
	if w.RecurRule != "" {
		detail["recur_rule"] = w.RecurRule
	}
	if !w.NextDueAt.IsZero() {
		detail["next_due_at"] = w.NextDueAt.Format(time.RFC3339)
	}
	b.RecordAuditEventDetail(memory.AuditEvent{
		Category:  "wake",
		Action:    "wake_fired",
		Channel:   ch,
		Target:    w.ID,
		Status:    "ok",
		Summary:   truncate(w.Note, 160),
		Timestamp: nowUTC,
	}, detail)
	b.Submit(Event{
		ID:        "wake:" + w.ID,
		Source:    "wake",
		Channel:   ch,
		Actor:     Actor{ID: "self", Name: b.Config.Name},
		Kind:      "wake_due",
		Content:   w.Note,
		Timestamp: nowUTC,
	})
}

func (b *Being) executeScheduledWakeCommand(ctx context.Context, w memory.Wake, ch string, firedAt time.Time) {
	timeoutSec := b.Config.Guard.BashTimeoutSeconds
	if timeoutSec <= 0 {
		timeoutSec = 60
	}
	if timeoutSec > 120 {
		timeoutSec = 120
	}
	execCtx, cancel := context.WithTimeout(ctx, time.Duration(timeoutSec)*time.Second)
	defer cancel()

	started := time.Now()
	out, exitCode, runErr := RunShellCommand(execCtx, b.Config.HomeDir, w.ExecCmd)
	durMs := time.Since(started).Milliseconds()
	mode := strings.ToLower(strings.TrimSpace(w.ExecMode))
	if mode == "" {
		mode = "attach"
	}

	if mode == "direct_card" {
		b.handleDirectCardWake(ctx, w, ch, firedAt, out, exitCode, runErr, durMs)
		return
	}

	// Default "attach" mode: attach pre-executed script output straight into the wake_due prompt.
	displayOut := strings.TrimSpace(out)
	if displayOut == "" {
		displayOut = "(无输出)"
	}
	if trunc, ok := TruncateUTF8Head(displayOut, attachExecOutputLimit); ok {
		displayOut = trunc + "\n...(命令输出已截断)"
	}
	status := "ok"
	if runErr != nil || exitCode != 0 {
		status = "error"
	}
	b.RecordAuditEventDetail(memory.AuditEvent{
		Category:   "wake",
		Action:     "wake_exec_attach",
		Channel:    ch,
		Target:     w.ID,
		Status:     status,
		DurationMs: durMs,
		Summary:    fmt.Sprintf("exec_cmd exit=%d (%dms): %s", exitCode, durMs, truncate(w.ExecCmd, 120)),
		Timestamp:  time.Now().UTC(),
	}, map[string]any{
		"exec_cmd":   w.ExecCmd,
		"exit_code":  exitCode,
		"recur_rule": w.RecurRule,
		"output":     truncate(displayOut, 800),
	})

	var enriched strings.Builder
	enriched.WriteString(strings.TrimSpace(w.Note))
	fmt.Fprintf(&enriched, "\n\n[唤醒前置命令已自动执行]\n命令: %s\n退出码: %d\n输出:\n%s", w.ExecCmd, exitCode, displayOut)

	b.Submit(Event{
		ID:        "wake:" + w.ID,
		Source:    "wake",
		Channel:   ch,
		Actor:     Actor{ID: "self", Name: b.Config.Name},
		Kind:      "wake_due",
		Content:   enriched.String(),
		Timestamp: time.Now().UTC(),
	})
}

func (b *Being) handleDirectCardWake(
	ctx context.Context,
	w memory.Wake,
	ch string,
	firedAt time.Time,
	out string,
	exitCode int,
	runErr error,
	execMs int64,
) {
	recordFailure := func(stage, reason string) {
		b.Logger.Warn("direct_card wake failed", "id", w.ID, "channel", ch, "stage", stage, "err", reason)
		failCount := b.bumpWakeFailureCount(w.ID)
		b.RecordAuditEventDetail(memory.AuditEvent{
			Category:   "wake",
			Action:     "direct_card_failed",
			Channel:    ch,
			Target:     w.ID,
			Status:     "error",
			DurationMs: execMs,
			Summary:    fmt.Sprintf("direct_card %s failed (#%d): %s", stage, failCount, truncate(reason, 160)),
			Timestamp:  time.Now().UTC(),
		}, map[string]any{
			"stage":                stage,
			"exec_cmd":             w.ExecCmd,
			"exit_code":            exitCode,
			"consecutive_failures": failCount,
			"error":                truncate(reason, 800),
		})
		if failCount == directCardAlertThreshold || (failCount > directCardAlertThreshold && failCount%6 == 0) {
			b.notifyDirectCardFailure(ctx, w, ch, failCount, stage, reason)
		}
	}

	if runErr != nil || exitCode != 0 {
		msg := strings.TrimSpace(out)
		if msg == "" && runErr != nil {
			msg = runErr.Error()
		}
		recordFailure("exec", fmt.Sprintf("exit=%d %s", exitCode, msg))
		return
	}

	if strings.TrimSpace(out) == "" {
		b.resetWakeFailureCount(w.ID)
		b.RecordAuditEventDetail(memory.AuditEvent{
			Category:   "wake",
			Action:     "direct_card_skipped",
			Channel:    ch,
			Target:     w.ID,
			Status:     "skipped",
			DurationMs: execMs,
			Summary:    "direct_card command produced empty output, skipped cleanly",
			Timestamp:  time.Now().UTC(),
		}, map[string]any{"exec_cmd": w.ExecCmd})
		return
	}

	briefing, perr := channel.ParseBriefingJSON(out)
	if perr != nil {
		recordFailure("parse", perr.Error())
		return
	}
	if len(briefing.Items) == 0 {
		b.resetWakeFailureCount(w.ID)
		b.RecordAuditEventDetail(memory.AuditEvent{
			Category:   "wake",
			Action:     "direct_card_skipped",
			Channel:    ch,
			Target:     w.ID,
			Status:     "skipped",
			DurationMs: execMs,
			Summary:    fmt.Sprintf("direct_card %q returned 0 items, skipped cleanly", briefing.Title),
			Timestamp:  time.Now().UTC(),
		}, map[string]any{"title": briefing.Title, "exec_cmd": w.ExecCmd})
		return
	}

	sendCtx, cancel := context.WithTimeout(ctx, 45*time.Second)
	defer cancel()
	sendStart := time.Now()
	msgID, serr := b.DeliverBriefing(sendCtx, ch, briefing, "", nil, w.ID)
	totalMs := execMs + time.Since(sendStart).Milliseconds()
	if serr != nil {
		recordFailure("send", serr.Error())
		return
	}

	b.resetWakeFailureCount(w.ID)
	b.Logger.Info(
		"direct_card wake delivered",
		"id", w.ID,
		"channel", ch,
		"title", briefing.Title,
		"items", len(briefing.Items),
		"msg_id", msgID,
		"total_ms", totalMs,
	)
	b.RecordAuditEventDetail(memory.AuditEvent{
		Category:   "wake",
		Action:     "direct_card_sent",
		Channel:    ch,
		Target:     w.ID,
		Status:     "ok",
		DurationMs: totalMs,
		Summary:    fmt.Sprintf("sent briefing %q (%d items) to %s", briefing.Title, len(briefing.Items), ch),
		Timestamp:  time.Now().UTC(),
	}, map[string]any{
		"title":       briefing.Title,
		"items":       len(briefing.Items),
		"msg_id":      msgID,
		"recur_rule":  w.RecurRule,
		"next_due_at": w.NextDueAt.Format(time.RFC3339),
		"fired_at":    firedAt.Format(time.RFC3339),
	})
}

func (b *Being) bumpWakeFailureCount(wakeID string) int {
	if b.Store == nil {
		return 1
	}
	key := "wake:fail:" + wakeID
	cur := 0
	if raw, err := b.Store.GetMeta(key); err == nil && strings.TrimSpace(raw) != "" {
		if n, perr := strconv.Atoi(strings.TrimSpace(raw)); perr == nil && n > 0 {
			cur = n
		}
	}
	cur++
	_ = b.Store.SetMeta(key, strconv.Itoa(cur))
	return cur
}

func (b *Being) resetWakeFailureCount(wakeID string) {
	if b.Store == nil {
		return
	}
	key := "wake:fail:" + wakeID
	if raw, err := b.Store.GetMeta(key); err == nil && strings.TrimSpace(raw) != "" && strings.TrimSpace(raw) != "0" {
		_ = b.Store.SetMeta(key, "0")
	}
}

func (b *Being) notifyDirectCardFailure(ctx context.Context, w memory.Wake, targetCh string, failCount int, stage, reason string) {
	alertText := fmt.Sprintf(
		"[定时快讯任务异常提醒]\n任务 %s（目标 %s，周期 %s）已连续失败 %d 次（阶段: %s）。\n最近错误：%s\n后续整点仍会自动继续尝试，可查看审计日志或调整任务。",
		w.ID, targetCh, w.RecurRule, failCount, stage, truncate(strings.TrimSpace(reason), 240),
	)
	masterCh := b.Config.MasterChannel()
	if masterCh != "" {
		if ch, ok := b.ChannelFor(masterCh); ok {
			sendCtx, cancel := context.WithTimeout(ctx, 15*time.Second)
			defer cancel()
			if _, err := ch.Send(sendCtx, channel.OutgoingMessage{Channel: masterCh, Text: alertText}); err == nil {
				if b.Store != nil {
					_ = b.Store.AppendEvent(memory.HistoryEntry{
						ID:        fmt.Sprintf("alert-%d", time.Now().UnixNano()),
						Source:    ch.Name(),
						Channel:   masterCh,
						Role:      "assistant",
						ActorID:   "self",
						ActorName: b.Config.Name,
						Kind:      "message",
						Content:   alertText,
						Timestamp: time.Now().UTC(),
					})
				}
				return
			}
		}
	}
	// Fallback: notify internally if master channel is unavailable.
	b.Submit(Event{
		ID:        fmt.Sprintf("wake-alert:%s:%d", w.ID, failCount),
		Source:    "wake",
		Channel:   "internal",
		Actor:     Actor{ID: "self", Name: b.Config.Name},
		Kind:      "wake_due",
		Content:   alertText,
		Timestamp: time.Now().UTC(),
	})
}

// hasImminentOneShotWake reports whether there is a non-recurring, non-retry wake due soon,
// so recurring daily schedules or far-future reminders never lock out idle_wander.
func hasImminentOneShotWake(pending []memory.Wake, now time.Time, window time.Duration) bool {
	cutoff := now.Add(window)
	for _, w := range pending {
		if strings.HasPrefix(w.ID, "jobretry:") {
			continue
		}
		if strings.TrimSpace(w.RecurRule) != "" {
			continue
		}
		if !w.DueAt.After(cutoff) {
			return true
		}
	}
	return false
}
