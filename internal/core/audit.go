package core

import (
	"fmt"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/memory"
)

// AuditEnabled reports whether structured audit persistence is active for this Being.
func (b *Being) AuditEnabled() bool {
	if b == nil || b.Store == nil {
		return false
	}
	if b.Config != nil && !b.Config.Audit.IsEnabled() {
		return false
	}
	return true
}

// NewTraceID generates a unique, chronologically sortable trace identifier.
func (b *Being) NewTraceID(prefix string) string {
	p := strings.TrimSpace(prefix)
	if p == "" {
		p = "trace"
	}
	seq := uint64(1)
	if b != nil {
		seq = b.traceSeq.Add(1)
	}
	return fmt.Sprintf("%s-%s-%05d", p, time.Now().UTC().Format("20060102T150405.000Z"), seq%100000)
}

func (b *Being) auditMaxArgBytes() int {
	if b != nil && b.Config != nil && b.Config.Audit.MaxArgBytes > 0 {
		return b.Config.Audit.MaxArgBytes
	}
	return 16384
}

func (b *Being) auditMaxOutputBytes() int {
	if b != nil && b.Config != nil && b.Config.Audit.MaxOutputBytes > 0 {
		return b.Config.Audit.MaxOutputBytes
	}
	return 16384
}

func (b *Being) auditMaxDetailBytes() int {
	if b != nil && b.Config != nil && b.Config.Audit.MaxDetailBytes > 0 {
		return b.Config.Audit.MaxDetailBytes
	}
	return 8192
}

// RecordAuditTurn persists or updates a turn/subtask/slash summary without disrupting execution.
func (b *Being) RecordAuditTurn(t memory.AuditTurn) {
	if !b.AuditEnabled() {
		return
	}
	if err := b.Store.UpsertAuditTurn(t); err != nil && b.Logger != nil {
		b.Logger.Warn("audit upsert turn failed", "trace_id", t.TraceID, "err", err)
	}
}

// RecordAuditToolCall redacts, bounds, and persists one tool invocation.
func (b *Being) RecordAuditToolCall(c memory.AuditToolCall) {
	if !b.AuditEnabled() {
		return
	}
	c.ArgumentsJSON = memory.SanitizeAuditRawArgs(c.ArgumentsJSON, b.auditMaxArgBytes())
	c.OutputText = memory.SanitizeAuditText(c.OutputText, b.auditMaxOutputBytes())
	if err := b.Store.AppendAuditToolCall(c); err != nil && b.Logger != nil {
		b.Logger.Warn("audit append tool call failed", "trace_id", c.TraceID, "tool", c.ResolvedTool, "err", err)
	}
}

// RecordAuditEvent persists one structured subsystem audit event.
func (b *Being) RecordAuditEvent(e memory.AuditEvent) {
	if !b.AuditEnabled() {
		return
	}
	e.DetailJSON = memory.SanitizeAuditJSON(e.DetailJSON, b.auditMaxDetailBytes(), "{}")
	if err := b.Store.AppendAuditEvent(e); err != nil && b.Logger != nil {
		b.Logger.Warn("audit append event failed", "category", e.Category, "action", e.Action, "err", err)
	}
}

// RecordAuditEventDetail is a convenience wrapper that encodes a detail map safely before persisting.
func (b *Being) RecordAuditEventDetail(e memory.AuditEvent, detail map[string]any) {
	if !b.AuditEnabled() {
		return
	}
	if len(detail) > 0 {
		e.DetailJSON = memory.EncodeAuditJSON(detail, b.auditMaxDetailBytes(), "{}")
	}
	b.RecordAuditEvent(e)
}

// PruneAudit removes expired audit records according to Config.Audit.RetentionDays.
func (b *Being) PruneAudit() {
	if !b.AuditEnabled() || b.Config == nil || b.Config.Audit.RetentionDays <= 0 {
		return
	}
	cutoff := time.Now().UTC().AddDate(0, 0, -b.Config.Audit.RetentionDays)
	removed, err := b.Store.PruneAuditBefore(cutoff)
	if err != nil {
		if b.Logger != nil {
			b.Logger.Warn("audit prune failed", "err", err)
		}
		return
	}
	if removed > 0 {
		if b.Logger != nil {
			b.Logger.Info("audit records pruned", "removed", removed, "retention_days", b.Config.Audit.RetentionDays)
		}
		b.RecordAuditEventDetail(memory.AuditEvent{
			Category: "system",
			Action:   "audit_prune",
			Target:   "audit",
			Status:   "ok",
			Summary:  fmt.Sprintf("pruned %d audit rows older than %d days", removed, b.Config.Audit.RetentionDays),
		}, map[string]any{
			"removed":        removed,
			"retention_days": b.Config.Audit.RetentionDays,
			"cutoff":         cutoff.Format(time.RFC3339),
		})
	}
}

func extractBatchTraceLink(batch []Event) (parentTraceID, rootTraceID string) {
	for i := len(batch) - 1; i >= 0; i-- {
		ev := batch[i]
		if ev.Meta == nil {
			continue
		}
		if p, ok := ev.Meta["parent_trace_id"].(string); ok && strings.TrimSpace(p) != "" && parentTraceID == "" {
			parentTraceID = strings.TrimSpace(p)
		}
		if r, ok := ev.Meta["root_trace_id"].(string); ok && strings.TrimSpace(r) != "" && rootTraceID == "" {
			rootTraceID = strings.TrimSpace(r)
		}
		if parentTraceID != "" && rootTraceID != "" {
			break
		}
	}
	if rootTraceID == "" {
		rootTraceID = parentTraceID
	}
	return parentTraceID, rootTraceID
}
