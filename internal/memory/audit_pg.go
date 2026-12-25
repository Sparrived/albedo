package memory

import (
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
)

func (s *pgStore) UpsertAuditTurn(t AuditTurn) error {
	ctx, cancel := s.ctx()
	defer cancel()

	var ended any
	if !t.EndedAt.IsZero() {
		ended = t.EndedAt.UTC()
	}
	_, err := s.pool.Exec(ctx,
		`INSERT INTO audit_turns (
			trace_id, parent_trace_id, root_trace_id, kind, source, trigger_kind,
			channel, actor_id, actor_name, is_master, trigger_event_ids, trigger_summary,
			model, status, error_text, steps, tool_count, tools_json, sent_count,
			prompt_tokens, cached_tokens, completion_tokens, total_tokens,
			llm_ms, tool_ms, elapsed_ms, thought, meta_json, started_at, ended_at
		) VALUES (
			$1, $2, $3, $4, $5, $6,
			$7, $8, $9, $10, $11::jsonb, $12,
			$13, $14, $15, $16, $17, $18::jsonb, $19,
			$20, $21, $22, $23,
			$24, $25, $26, $27, $28::jsonb, $29, $30
		)
		ON CONFLICT (trace_id) DO UPDATE SET
			parent_trace_id   = EXCLUDED.parent_trace_id,
			root_trace_id     = EXCLUDED.root_trace_id,
			kind              = EXCLUDED.kind,
			source            = EXCLUDED.source,
			trigger_kind      = EXCLUDED.trigger_kind,
			channel           = EXCLUDED.channel,
			actor_id          = EXCLUDED.actor_id,
			actor_name        = EXCLUDED.actor_name,
			is_master         = EXCLUDED.is_master,
			trigger_event_ids = EXCLUDED.trigger_event_ids,
			trigger_summary   = EXCLUDED.trigger_summary,
			model             = EXCLUDED.model,
			status            = EXCLUDED.status,
			error_text        = EXCLUDED.error_text,
			steps             = EXCLUDED.steps,
			tool_count        = EXCLUDED.tool_count,
			tools_json        = EXCLUDED.tools_json,
			sent_count        = EXCLUDED.sent_count,
			prompt_tokens     = EXCLUDED.prompt_tokens,
			cached_tokens     = EXCLUDED.cached_tokens,
			completion_tokens = EXCLUDED.completion_tokens,
			total_tokens      = EXCLUDED.total_tokens,
			llm_ms            = EXCLUDED.llm_ms,
			tool_ms           = EXCLUDED.tool_ms,
			elapsed_ms        = EXCLUDED.elapsed_ms,
			thought           = EXCLUDED.thought,
			meta_json         = EXCLUDED.meta_json,
			ended_at          = EXCLUDED.ended_at`,
		sanitizePGText(t.TraceID),
		sanitizePGText(t.ParentTraceID),
		sanitizePGText(t.RootTraceID),
		sanitizePGText(t.Kind),
		sanitizePGText(t.Source),
		sanitizePGText(t.TriggerKind),
		sanitizePGText(t.Channel),
		sanitizePGText(t.ActorID),
		sanitizePGText(t.ActorName),
		t.IsMaster,
		sanitizePGJSON(t.TriggerEventIDs),
		sanitizePGText(t.TriggerSummary),
		sanitizePGText(t.Model),
		sanitizePGText(t.Status),
		sanitizePGText(t.ErrorText),
		t.Steps,
		t.ToolCount,
		sanitizePGJSON(t.ToolsJSON),
		t.SentCount,
		t.PromptTokens,
		t.CachedTokens,
		t.CompletionTokens,
		t.TotalTokens,
		t.LLMMs,
		t.ToolMs,
		t.ElapsedMs,
		sanitizePGText(t.Thought),
		sanitizePGJSON(t.MetaJSON),
		t.StartedAt.UTC(),
		ended,
	)
	return err
}

func (s *pgStore) AppendAuditToolCall(c AuditToolCall) error {
	ctx, cancel := s.ctx()
	defer cancel()

	_, err := s.pool.Exec(ctx,
		`INSERT INTO audit_tool_calls (
			trace_id, root_trace_id, runner, step, call_index, tool_call_id,
			tool_name, resolved_tool, tool_group, channel, actor_id, actor_name, is_master,
			arguments_json, output_text, output_bytes, media_json,
			status, is_error, end_turn, concurrent, duration_ms, started_at
		) VALUES (
			$1, $2, $3, $4, $5, $6,
			$7, $8, $9, $10, $11, $12, $13,
			$14, $15, $16, $17::jsonb,
			$18, $19, $20, $21, $22, $23
		)`,
		sanitizePGText(c.TraceID),
		sanitizePGText(c.RootTraceID),
		sanitizePGText(c.Runner),
		c.Step,
		c.CallIndex,
		sanitizePGText(c.ToolCallID),
		sanitizePGText(c.ToolName),
		sanitizePGText(c.ResolvedTool),
		sanitizePGText(c.ToolGroup),
		sanitizePGText(c.Channel),
		sanitizePGText(c.ActorID),
		sanitizePGText(c.ActorName),
		c.IsMaster,
		sanitizePGText(c.ArgumentsJSON),
		sanitizePGText(c.OutputText),
		c.OutputBytes,
		sanitizePGJSON(c.MediaJSON),
		sanitizePGText(c.Status),
		c.IsError,
		c.EndTurn,
		c.Concurrent,
		c.DurationMs,
		c.StartedAt.UTC(),
	)
	return err
}

func (s *pgStore) AppendAuditEvent(e AuditEvent) error {
	ctx, cancel := s.ctx()
	defer cancel()

	_, err := s.pool.Exec(ctx,
		`INSERT INTO audit_logs (
			trace_id, parent_trace_id, root_trace_id, category, action,
			channel, actor_id, actor_name, target, status,
			duration_ms, summary, detail_json, ts
		) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13::jsonb, $14)`,
		sanitizePGText(e.TraceID),
		sanitizePGText(e.ParentTraceID),
		sanitizePGText(e.RootTraceID),
		sanitizePGText(e.Category),
		sanitizePGText(e.Action),
		sanitizePGText(e.Channel),
		sanitizePGText(e.ActorID),
		sanitizePGText(e.ActorName),
		sanitizePGText(e.Target),
		sanitizePGText(e.Status),
		e.DurationMs,
		sanitizePGText(e.Summary),
		sanitizePGJSON(e.DetailJSON),
		e.Timestamp.UTC(),
	)
	return err
}

func scanPGAuditTurns(rows pgx.Rows) ([]AuditTurn, error) {
	var out []AuditTurn
	for rows.Next() {
		var t AuditTurn
		var ended *time.Time
		if err := rows.Scan(
			&t.TraceID, &t.ParentTraceID, &t.RootTraceID, &t.Kind, &t.Source, &t.TriggerKind,
			&t.Channel, &t.ActorID, &t.ActorName, &t.IsMaster, &t.TriggerEventIDs, &t.TriggerSummary,
			&t.Model, &t.Status, &t.ErrorText, &t.Steps, &t.ToolCount, &t.ToolsJSON, &t.SentCount,
			&t.PromptTokens, &t.CachedTokens, &t.CompletionTokens, &t.TotalTokens,
			&t.LLMMs, &t.ToolMs, &t.ElapsedMs, &t.Thought, &t.MetaJSON, &t.StartedAt, &ended,
		); err != nil {
			return nil, err
		}
		t.StartedAt = t.StartedAt.UTC()
		if ended != nil {
			t.EndedAt = ended.UTC()
		}
		out = append(out, t)
	}
	return out, rows.Err()
}

func scanPGAuditToolCalls(rows pgx.Rows) ([]AuditToolCall, error) {
	var out []AuditToolCall
	for rows.Next() {
		var c AuditToolCall
		if err := rows.Scan(
			&c.Seq, &c.TraceID, &c.RootTraceID, &c.Runner, &c.Step, &c.CallIndex, &c.ToolCallID,
			&c.ToolName, &c.ResolvedTool, &c.ToolGroup, &c.Channel, &c.ActorID, &c.ActorName, &c.IsMaster,
			&c.ArgumentsJSON, &c.OutputText, &c.OutputBytes, &c.MediaJSON,
			&c.Status, &c.IsError, &c.EndTurn, &c.Concurrent, &c.DurationMs, &c.StartedAt,
		); err != nil {
			return nil, err
		}
		c.StartedAt = c.StartedAt.UTC()
		out = append(out, c)
	}
	return out, rows.Err()
}

func scanPGAuditEvents(rows pgx.Rows) ([]AuditEvent, error) {
	var out []AuditEvent
	for rows.Next() {
		var e AuditEvent
		if err := rows.Scan(
			&e.Seq, &e.TraceID, &e.ParentTraceID, &e.RootTraceID, &e.Category, &e.Action,
			&e.Channel, &e.ActorID, &e.ActorName, &e.Target, &e.Status,
			&e.DurationMs, &e.Summary, &e.DetailJSON, &e.Timestamp,
		); err != nil {
			return nil, err
		}
		e.Timestamp = e.Timestamp.UTC()
		out = append(out, e)
	}
	return out, rows.Err()
}

func (s *pgStore) QueryAuditTurns(f AuditTurnFilter) ([]AuditTurn, error) {
	limit := f.Limit
	if limit <= 0 || limit > 500 {
		limit = 30
	}
	ctx, cancel := s.ctx()
	defer cancel()

	var conds []string
	var args []any
	argIdx := 1
	add := func(cond string, vals ...any) {
		conds = append(conds, cond)
		args = append(args, vals...)
		argIdx += len(vals)
	}
	if v := strings.TrimSpace(f.Channel); v != "" {
		add(fmt.Sprintf("channel = $%d", argIdx), v)
	}
	if v := strings.TrimSpace(f.Status); v != "" {
		add(fmt.Sprintf("status = $%d", argIdx), v)
	}
	if v := strings.TrimSpace(f.Source); v != "" {
		add(fmt.Sprintf("source = $%d", argIdx), v)
	}
	if v := strings.TrimSpace(f.Kind); v != "" {
		add(fmt.Sprintf("kind = $%d", argIdx), v)
	}
	if v := strings.TrimSpace(f.RootTraceID); v != "" {
		add(fmt.Sprintf("(root_trace_id = $%d OR trace_id = $%d)", argIdx, argIdx+1), v, v)
	}
	if !f.Since.IsZero() {
		add(fmt.Sprintf("started_at >= $%d", argIdx), f.Since.UTC())
	}
	where := ""
	if len(conds) > 0 {
		where = "WHERE " + strings.Join(conds, " AND ")
	}
	args = append(args, limit)
	rows, err := s.pool.Query(ctx,
		fmt.Sprintf(`SELECT trace_id, parent_trace_id, root_trace_id, kind, source, trigger_kind,
		                    channel, actor_id, actor_name, is_master, trigger_event_ids::text, trigger_summary,
		                    model, status, error_text, steps, tool_count, tools_json::text, sent_count,
		                    prompt_tokens, cached_tokens, completion_tokens, total_tokens,
		                    llm_ms, tool_ms, elapsed_ms, thought, meta_json::text, started_at, ended_at
		             FROM audit_turns %s ORDER BY started_at DESC LIMIT $%d`, where, argIdx),
		args...,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return scanPGAuditTurns(rows)
}

func (s *pgStore) QueryAuditToolCalls(f AuditToolCallFilter) ([]AuditToolCall, error) {
	limit := f.Limit
	if limit <= 0 || limit > 500 {
		limit = 50
	}
	ctx, cancel := s.ctx()
	defer cancel()

	var conds []string
	var args []any
	argIdx := 1
	add := func(cond string, vals ...any) {
		conds = append(conds, cond)
		args = append(args, vals...)
		argIdx += len(vals)
	}
	if v := strings.TrimSpace(f.TraceID); v != "" {
		add(fmt.Sprintf("trace_id = $%d", argIdx), v)
	}
	if v := strings.TrimSpace(f.RootTraceID); v != "" {
		add(fmt.Sprintf("(root_trace_id = $%d OR trace_id = $%d)", argIdx, argIdx+1), v, v)
	}
	if v := strings.TrimSpace(f.Tool); v != "" {
		add(fmt.Sprintf("(resolved_tool = $%d OR tool_name = $%d OR resolved_tool ILIKE $%d ESCAPE '\\')", argIdx, argIdx+1, argIdx+2),
			v, v, "%"+escapeLikePattern(v)+"%")
	}
	if v := strings.TrimSpace(f.Channel); v != "" {
		add(fmt.Sprintf("channel = $%d", argIdx), v)
	}
	if v := strings.TrimSpace(f.Status); v != "" {
		add(fmt.Sprintf("status = $%d", argIdx), v)
	}
	if v := strings.TrimSpace(f.Query); v != "" {
		like := "%" + escapeLikePattern(v) + "%"
		add(fmt.Sprintf("(arguments_json ILIKE $%d ESCAPE '\\' OR output_text ILIKE $%d ESCAPE '\\' OR resolved_tool ILIKE $%d ESCAPE '\\')", argIdx, argIdx+1, argIdx+2),
			like, like, like)
	}
	if !f.Since.IsZero() {
		add(fmt.Sprintf("started_at >= $%d", argIdx), f.Since.UTC())
	}
	where := ""
	if len(conds) > 0 {
		where = "WHERE " + strings.Join(conds, " AND ")
	}
	args = append(args, limit)
	rows, err := s.pool.Query(ctx,
		fmt.Sprintf(`SELECT seq, trace_id, root_trace_id, runner, step, call_index, tool_call_id,
		                    tool_name, resolved_tool, tool_group, channel, actor_id, actor_name, is_master,
		                    arguments_json, output_text, output_bytes, media_json::text,
		                    status, is_error, end_turn, concurrent, duration_ms, started_at
		             FROM audit_tool_calls %s ORDER BY seq DESC LIMIT $%d`, where, argIdx),
		args...,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return scanPGAuditToolCalls(rows)
}

func (s *pgStore) QueryAuditEvents(f AuditEventFilter) ([]AuditEvent, error) {
	limit := f.Limit
	if limit <= 0 || limit > 500 {
		limit = 50
	}
	ctx, cancel := s.ctx()
	defer cancel()

	var conds []string
	var args []any
	argIdx := 1
	add := func(cond string, vals ...any) {
		conds = append(conds, cond)
		args = append(args, vals...)
		argIdx += len(vals)
	}
	if v := strings.TrimSpace(f.TraceID); v != "" {
		add(fmt.Sprintf("trace_id = $%d", argIdx), v)
	}
	if v := strings.TrimSpace(f.RootTraceID); v != "" {
		add(fmt.Sprintf("(root_trace_id = $%d OR trace_id = $%d)", argIdx, argIdx+1), v, v)
	}
	if v := strings.TrimSpace(f.Category); v != "" {
		add(fmt.Sprintf("category = $%d", argIdx), v)
	}
	if v := strings.TrimSpace(f.Action); v != "" {
		add(fmt.Sprintf("action = $%d", argIdx), v)
	}
	if v := strings.TrimSpace(f.Channel); v != "" {
		add(fmt.Sprintf("channel = $%d", argIdx), v)
	}
	if v := strings.TrimSpace(f.Status); v != "" {
		add(fmt.Sprintf("status = $%d", argIdx), v)
	}
	if v := strings.TrimSpace(f.Query); v != "" {
		like := "%" + escapeLikePattern(v) + "%"
		add(fmt.Sprintf("(summary ILIKE $%d ESCAPE '\\' OR detail_json::text ILIKE $%d ESCAPE '\\' OR target ILIKE $%d ESCAPE '\\')", argIdx, argIdx+1, argIdx+2),
			like, like, like)
	}
	if !f.Since.IsZero() {
		add(fmt.Sprintf("ts >= $%d", argIdx), f.Since.UTC())
	}
	where := ""
	if len(conds) > 0 {
		where = "WHERE " + strings.Join(conds, " AND ")
	}
	args = append(args, limit)
	rows, err := s.pool.Query(ctx,
		fmt.Sprintf(`SELECT seq, trace_id, parent_trace_id, root_trace_id, category, action,
		                    channel, actor_id, actor_name, target, status,
		                    duration_ms, summary, detail_json::text, ts
		             FROM audit_logs %s ORDER BY seq DESC LIMIT $%d`, where, argIdx),
		args...,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return scanPGAuditEvents(rows)
}

func (s *pgStore) GetAuditTrace(traceID string) (*AuditTrace, error) {
	if traceID == "" {
		return nil, nil
	}
	ctx, cancel := s.ctx()
	defer cancel()

	root := traceID
	var found string
	if err := s.pool.QueryRow(ctx, `SELECT root_trace_id FROM audit_turns WHERE trace_id = $1 LIMIT 1`, traceID).Scan(&found); err == nil && found != "" {
		root = found
	} else if !errors.Is(err, pgx.ErrNoRows) && err != nil {
		return nil, err
	} else if err := s.pool.QueryRow(ctx, `SELECT root_trace_id FROM audit_tool_calls WHERE trace_id = $1 AND root_trace_id != '' LIMIT 1`, traceID).Scan(&found); err == nil && found != "" {
		root = found
	} else if err := s.pool.QueryRow(ctx, `SELECT root_trace_id FROM audit_logs WHERE trace_id = $1 AND root_trace_id != '' LIMIT 1`, traceID).Scan(&found); err == nil && found != "" {
		root = found
	}

	turnRows, err := s.pool.Query(ctx,
		`SELECT trace_id, parent_trace_id, root_trace_id, kind, source, trigger_kind,
		        channel, actor_id, actor_name, is_master, trigger_event_ids::text, trigger_summary,
		        model, status, error_text, steps, tool_count, tools_json::text, sent_count,
		        prompt_tokens, cached_tokens, completion_tokens, total_tokens,
		        llm_ms, tool_ms, elapsed_ms, thought, meta_json::text, started_at, ended_at
		 FROM audit_turns
		 WHERE root_trace_id = $1 OR trace_id = $2
		 ORDER BY started_at ASC`,
		root, traceID,
	)
	if err != nil {
		return nil, err
	}
	turns, err := scanPGAuditTurns(turnRows)
	turnRows.Close()
	if err != nil {
		return nil, err
	}

	toolRows, err := s.pool.Query(ctx,
		`SELECT seq, trace_id, root_trace_id, runner, step, call_index, tool_call_id,
		        tool_name, resolved_tool, tool_group, channel, actor_id, actor_name, is_master,
		        arguments_json, output_text, output_bytes, media_json::text,
		        status, is_error, end_turn, concurrent, duration_ms, started_at
		 FROM audit_tool_calls
		 WHERE root_trace_id = $1 OR trace_id = $2
		 ORDER BY started_at ASC, step ASC, call_index ASC, seq ASC`,
		root, traceID,
	)
	if err != nil {
		return nil, err
	}
	tools, err := scanPGAuditToolCalls(toolRows)
	toolRows.Close()
	if err != nil {
		return nil, err
	}

	evRows, err := s.pool.Query(ctx,
		`SELECT seq, trace_id, parent_trace_id, root_trace_id, category, action,
		        channel, actor_id, actor_name, target, status,
		        duration_ms, summary, detail_json::text, ts
		 FROM audit_logs
		 WHERE root_trace_id = $1 OR trace_id = $2
		 ORDER BY ts ASC, seq ASC`,
		root, traceID,
	)
	if err != nil {
		return nil, err
	}
	events, err := scanPGAuditEvents(evRows)
	evRows.Close()
	if err != nil {
		return nil, err
	}

	return &AuditTrace{
		TraceID:     traceID,
		RootTraceID: root,
		Turns:       turns,
		ToolCalls:   tools,
		Events:      events,
	}, nil
}

func (s *pgStore) AuditStats(since time.Time) (AuditStats, error) {
	ctx, cancel := s.ctx()
	defer cancel()

	stats := AuditStats{Since: since}
	turnWhere := ""
	var turnArgs []any
	if !since.IsZero() {
		turnWhere = "WHERE started_at >= $1"
		turnArgs = append(turnArgs, since.UTC())
	}
	if err := s.pool.QueryRow(ctx,
		`SELECT COUNT(*),
		        COALESCE(SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END), 0),
		        COALESCE(SUM(prompt_tokens), 0),
		        COALESCE(SUM(cached_tokens), 0),
		        COALESCE(SUM(total_tokens), 0)
		 FROM audit_turns `+turnWhere,
		turnArgs...,
	).Scan(&stats.TurnCount, &stats.TurnErrorCount, &stats.PromptTokens, &stats.CachedTokens, &stats.TotalTokens); err != nil {
		return stats, err
	}

	if err := s.pool.QueryRow(ctx,
		`SELECT COUNT(*), COALESCE(SUM(CASE WHEN is_error OR status = 'error' THEN 1 ELSE 0 END), 0)
		 FROM audit_tool_calls `+turnWhere,
		turnArgs...,
	).Scan(&stats.ToolCallCount, &stats.ToolErrorCount); err != nil {
		return stats, err
	}

	evWhere := ""
	var evArgs []any
	if !since.IsZero() {
		evWhere = "WHERE ts >= $1"
		evArgs = append(evArgs, since.UTC())
	}
	if err := s.pool.QueryRow(ctx,
		`SELECT COUNT(*), COALESCE(SUM(CASE WHEN status IN ('error', 'denied') THEN 1 ELSE 0 END), 0)
		 FROM audit_logs `+evWhere,
		evArgs...,
	).Scan(&stats.EventCount, &stats.EventErrorCount); err != nil {
		return stats, err
	}

	tRows, err := s.pool.Query(ctx,
		`SELECT resolved_tool,
		        COUNT(*) AS cnt,
		        COALESCE(SUM(CASE WHEN is_error OR status = 'error' THEN 1 ELSE 0 END), 0) AS errs,
		        COALESCE(SUM(duration_ms), 0) AS total_ms
		 FROM audit_tool_calls `+turnWhere+`
		 GROUP BY resolved_tool
		 ORDER BY cnt DESC, resolved_tool ASC
		 LIMIT 20`,
		turnArgs...,
	)
	if err != nil {
		return stats, err
	}
	for tRows.Next() {
		var ts AuditToolStat
		if err := tRows.Scan(&ts.Tool, &ts.Calls, &ts.Errors, &ts.TotalMs); err != nil {
			tRows.Close()
			return stats, err
		}
		if ts.Calls > 0 {
			ts.AvgMs = ts.TotalMs / ts.Calls
		}
		stats.TopTools = append(stats.TopTools, ts)
	}
	tRows.Close()

	cRows, err := s.pool.Query(ctx,
		`SELECT category,
		        COUNT(*) AS cnt,
		        COALESCE(SUM(CASE WHEN status IN ('error', 'denied') THEN 1 ELSE 0 END), 0) AS errs
		 FROM audit_logs `+evWhere+`
		 GROUP BY category
		 ORDER BY cnt DESC, category ASC`,
		evArgs...,
	)
	if err != nil {
		return stats, err
	}
	for cRows.Next() {
		var cs AuditCategoryStat
		if err := cRows.Scan(&cs.Category, &cs.Events, &cs.Errors); err != nil {
			cRows.Close()
			return stats, err
		}
		stats.Categories = append(stats.Categories, cs)
	}
	cRows.Close()

	return stats, nil
}

func (s *pgStore) PruneAuditBefore(cutoff time.Time) (int64, error) {
	ctx, cancel := s.ctx()
	defer cancel()

	cut := cutoff.UTC()
	var total int64
	for _, q := range []string{
		`DELETE FROM audit_tool_calls WHERE started_at < $1`,
		`DELETE FROM audit_logs WHERE ts < $1`,
		`DELETE FROM audit_turns WHERE started_at < $1`,
	} {
		tag, err := s.pool.Exec(ctx, q, cut)
		if err != nil {
			return total, err
		}
		total += tag.RowsAffected()
	}
	return total, nil
}
