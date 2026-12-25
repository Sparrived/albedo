package memory

import (
	"database/sql"
	"strings"
	"time"
)

func (s *sqliteStore) UpsertAuditTurn(t AuditTurn) error {
	isMaster := 0
	if t.IsMaster {
		isMaster = 1
	}
	ended := ""
	if !t.EndedAt.IsZero() {
		ended = t.EndedAt.UTC().Format(time.RFC3339Nano)
	}
	_, err := s.db.Exec(
		`INSERT INTO audit_turns (
			trace_id, parent_trace_id, root_trace_id, kind, source, trigger_kind,
			channel, actor_id, actor_name, is_master, trigger_event_ids, trigger_summary,
			model, status, error_text, steps, tool_count, tools_json, sent_count,
			prompt_tokens, cached_tokens, completion_tokens, total_tokens,
			llm_ms, tool_ms, elapsed_ms, thought, meta_json, started_at, ended_at
		) VALUES (
			?, ?, ?, ?, ?, ?,
			?, ?, ?, ?, ?, ?,
			?, ?, ?, ?, ?, ?, ?,
			?, ?, ?, ?,
			?, ?, ?, ?, ?, ?, ?
		)
		ON CONFLICT(trace_id) DO UPDATE SET
			parent_trace_id   = excluded.parent_trace_id,
			root_trace_id     = excluded.root_trace_id,
			kind              = excluded.kind,
			source            = excluded.source,
			trigger_kind      = excluded.trigger_kind,
			channel           = excluded.channel,
			actor_id          = excluded.actor_id,
			actor_name        = excluded.actor_name,
			is_master         = excluded.is_master,
			trigger_event_ids = excluded.trigger_event_ids,
			trigger_summary   = excluded.trigger_summary,
			model             = excluded.model,
			status            = excluded.status,
			error_text        = excluded.error_text,
			steps             = excluded.steps,
			tool_count        = excluded.tool_count,
			tools_json        = excluded.tools_json,
			sent_count        = excluded.sent_count,
			prompt_tokens     = excluded.prompt_tokens,
			cached_tokens     = excluded.cached_tokens,
			completion_tokens = excluded.completion_tokens,
			total_tokens      = excluded.total_tokens,
			llm_ms            = excluded.llm_ms,
			tool_ms           = excluded.tool_ms,
			elapsed_ms        = excluded.elapsed_ms,
			thought           = excluded.thought,
			meta_json         = excluded.meta_json,
			ended_at          = excluded.ended_at`,
		t.TraceID, t.ParentTraceID, t.RootTraceID, t.Kind, t.Source, t.TriggerKind,
		t.Channel, t.ActorID, t.ActorName, isMaster, t.TriggerEventIDs, t.TriggerSummary,
		t.Model, t.Status, t.ErrorText, t.Steps, t.ToolCount, t.ToolsJSON, t.SentCount,
		t.PromptTokens, t.CachedTokens, t.CompletionTokens, t.TotalTokens,
		t.LLMMs, t.ToolMs, t.ElapsedMs, t.Thought, t.MetaJSON, t.StartedAt.UTC().Format(time.RFC3339Nano), ended,
	)
	return err
}

func (s *sqliteStore) AppendAuditToolCall(c AuditToolCall) error {
	isMaster, isErr, endTurn, conc := 0, 0, 0, 0
	if c.IsMaster {
		isMaster = 1
	}
	if c.IsError {
		isErr = 1
	}
	if c.EndTurn {
		endTurn = 1
	}
	if c.Concurrent {
		conc = 1
	}
	_, err := s.db.Exec(
		`INSERT INTO audit_tool_calls (
			trace_id, root_trace_id, runner, step, call_index, tool_call_id,
			tool_name, resolved_tool, tool_group, channel, actor_id, actor_name, is_master,
			arguments_json, output_text, output_bytes, media_json,
			status, is_error, end_turn, concurrent, duration_ms, started_at
		) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		c.TraceID, c.RootTraceID, c.Runner, c.Step, c.CallIndex, c.ToolCallID,
		c.ToolName, c.ResolvedTool, c.ToolGroup, c.Channel, c.ActorID, c.ActorName, isMaster,
		c.ArgumentsJSON, c.OutputText, c.OutputBytes, c.MediaJSON,
		c.Status, isErr, endTurn, conc, c.DurationMs, c.StartedAt.UTC().Format(time.RFC3339Nano),
	)
	return err
}

func (s *sqliteStore) AppendAuditEvent(e AuditEvent) error {
	_, err := s.db.Exec(
		`INSERT INTO audit_logs (
			trace_id, parent_trace_id, root_trace_id, category, action,
			channel, actor_id, actor_name, target, status,
			duration_ms, summary, detail_json, ts
		) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		e.TraceID, e.ParentTraceID, e.RootTraceID, e.Category, e.Action,
		e.Channel, e.ActorID, e.ActorName, e.Target, e.Status,
		e.DurationMs, e.Summary, e.DetailJSON, e.Timestamp.UTC().Format(time.RFC3339Nano),
	)
	return err
}

func scanSQLiteAuditTurns(rows *sql.Rows) ([]AuditTurn, error) {
	var out []AuditTurn
	for rows.Next() {
		var t AuditTurn
		var isMaster int
		var started, ended string
		if err := rows.Scan(
			&t.TraceID, &t.ParentTraceID, &t.RootTraceID, &t.Kind, &t.Source, &t.TriggerKind,
			&t.Channel, &t.ActorID, &t.ActorName, &isMaster, &t.TriggerEventIDs, &t.TriggerSummary,
			&t.Model, &t.Status, &t.ErrorText, &t.Steps, &t.ToolCount, &t.ToolsJSON, &t.SentCount,
			&t.PromptTokens, &t.CachedTokens, &t.CompletionTokens, &t.TotalTokens,
			&t.LLMMs, &t.ToolMs, &t.ElapsedMs, &t.Thought, &t.MetaJSON, &started, &ended,
		); err != nil {
			return nil, err
		}
		t.IsMaster = isMaster != 0
		t.StartedAt = parseSQLiteTime(started)
		if ended != "" {
			t.EndedAt = parseSQLiteTime(ended)
		}
		out = append(out, t)
	}
	return out, rows.Err()
}

func scanSQLiteAuditToolCalls(rows *sql.Rows) ([]AuditToolCall, error) {
	var out []AuditToolCall
	for rows.Next() {
		var c AuditToolCall
		var isMaster, isErr, endTurn, conc int
		var started string
		if err := rows.Scan(
			&c.Seq, &c.TraceID, &c.RootTraceID, &c.Runner, &c.Step, &c.CallIndex, &c.ToolCallID,
			&c.ToolName, &c.ResolvedTool, &c.ToolGroup, &c.Channel, &c.ActorID, &c.ActorName, &isMaster,
			&c.ArgumentsJSON, &c.OutputText, &c.OutputBytes, &c.MediaJSON,
			&c.Status, &isErr, &endTurn, &conc, &c.DurationMs, &started,
		); err != nil {
			return nil, err
		}
		c.IsMaster = isMaster != 0
		c.IsError = isErr != 0
		c.EndTurn = endTurn != 0
		c.Concurrent = conc != 0
		c.StartedAt = parseSQLiteTime(started)
		out = append(out, c)
	}
	return out, rows.Err()
}

func scanSQLiteAuditEvents(rows *sql.Rows) ([]AuditEvent, error) {
	var out []AuditEvent
	for rows.Next() {
		var e AuditEvent
		var ts string
		if err := rows.Scan(
			&e.Seq, &e.TraceID, &e.ParentTraceID, &e.RootTraceID, &e.Category, &e.Action,
			&e.Channel, &e.ActorID, &e.ActorName, &e.Target, &e.Status,
			&e.DurationMs, &e.Summary, &e.DetailJSON, &ts,
		); err != nil {
			return nil, err
		}
		e.Timestamp = parseSQLiteTime(ts)
		out = append(out, e)
	}
	return out, rows.Err()
}

func (s *sqliteStore) QueryAuditTurns(f AuditTurnFilter) ([]AuditTurn, error) {
	limit := f.Limit
	if limit <= 0 || limit > 500 {
		limit = 30
	}
	var conds []string
	var args []any
	if v := strings.TrimSpace(f.Channel); v != "" {
		conds = append(conds, "channel = ?")
		args = append(args, v)
	}
	if v := strings.TrimSpace(f.Status); v != "" {
		conds = append(conds, "status = ?")
		args = append(args, v)
	}
	if v := strings.TrimSpace(f.Source); v != "" {
		conds = append(conds, "source = ?")
		args = append(args, v)
	}
	if v := strings.TrimSpace(f.Kind); v != "" {
		conds = append(conds, "kind = ?")
		args = append(args, v)
	}
	if v := strings.TrimSpace(f.RootTraceID); v != "" {
		conds = append(conds, "(root_trace_id = ? OR trace_id = ?)")
		args = append(args, v, v)
	}
	if !f.Since.IsZero() {
		conds = append(conds, "started_at >= ?")
		args = append(args, f.Since.UTC().Format(time.RFC3339Nano))
	}
	where := ""
	if len(conds) > 0 {
		where = "WHERE " + strings.Join(conds, " AND ")
	}
	args = append(args, limit)
	rows, err := s.db.Query(
		`SELECT trace_id, parent_trace_id, root_trace_id, kind, source, trigger_kind,
		        channel, actor_id, actor_name, is_master, trigger_event_ids, trigger_summary,
		        model, status, error_text, steps, tool_count, tools_json, sent_count,
		        prompt_tokens, cached_tokens, completion_tokens, total_tokens,
		        llm_ms, tool_ms, elapsed_ms, thought, meta_json, started_at, ended_at
		 FROM audit_turns `+where+` ORDER BY started_at DESC LIMIT ?`,
		args...,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return scanSQLiteAuditTurns(rows)
}

func (s *sqliteStore) QueryAuditToolCalls(f AuditToolCallFilter) ([]AuditToolCall, error) {
	limit := f.Limit
	if limit <= 0 || limit > 500 {
		limit = 50
	}
	var conds []string
	var args []any
	if v := strings.TrimSpace(f.TraceID); v != "" {
		conds = append(conds, "trace_id = ?")
		args = append(args, v)
	}
	if v := strings.TrimSpace(f.RootTraceID); v != "" {
		conds = append(conds, "(root_trace_id = ? OR trace_id = ?)")
		args = append(args, v, v)
	}
	if v := strings.TrimSpace(f.Tool); v != "" {
		conds = append(conds, "(resolved_tool = ? OR tool_name = ? OR resolved_tool LIKE ?)")
		args = append(args, v, v, "%"+v+"%")
	}
	if v := strings.TrimSpace(f.Channel); v != "" {
		conds = append(conds, "channel = ?")
		args = append(args, v)
	}
	if v := strings.TrimSpace(f.Status); v != "" {
		conds = append(conds, "status = ?")
		args = append(args, v)
	}
	if v := strings.TrimSpace(f.Query); v != "" {
		like := "%" + v + "%"
		conds = append(conds, "(arguments_json LIKE ? OR output_text LIKE ? OR resolved_tool LIKE ?)")
		args = append(args, like, like, like)
	}
	if !f.Since.IsZero() {
		conds = append(conds, "started_at >= ?")
		args = append(args, f.Since.UTC().Format(time.RFC3339Nano))
	}
	where := ""
	if len(conds) > 0 {
		where = "WHERE " + strings.Join(conds, " AND ")
	}
	args = append(args, limit)
	rows, err := s.db.Query(
		`SELECT seq, trace_id, root_trace_id, runner, step, call_index, tool_call_id,
		        tool_name, resolved_tool, tool_group, channel, actor_id, actor_name, is_master,
		        arguments_json, output_text, output_bytes, media_json,
		        status, is_error, end_turn, concurrent, duration_ms, started_at
		 FROM audit_tool_calls `+where+` ORDER BY seq DESC LIMIT ?`,
		args...,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return scanSQLiteAuditToolCalls(rows)
}

func (s *sqliteStore) QueryAuditEvents(f AuditEventFilter) ([]AuditEvent, error) {
	limit := f.Limit
	if limit <= 0 || limit > 500 {
		limit = 50
	}
	var conds []string
	var args []any
	if v := strings.TrimSpace(f.TraceID); v != "" {
		conds = append(conds, "trace_id = ?")
		args = append(args, v)
	}
	if v := strings.TrimSpace(f.RootTraceID); v != "" {
		conds = append(conds, "(root_trace_id = ? OR trace_id = ?)")
		args = append(args, v, v)
	}
	if v := strings.TrimSpace(f.Category); v != "" {
		conds = append(conds, "category = ?")
		args = append(args, v)
	}
	if v := strings.TrimSpace(f.Action); v != "" {
		conds = append(conds, "action = ?")
		args = append(args, v)
	}
	if v := strings.TrimSpace(f.Channel); v != "" {
		conds = append(conds, "channel = ?")
		args = append(args, v)
	}
	if v := strings.TrimSpace(f.Status); v != "" {
		conds = append(conds, "status = ?")
		args = append(args, v)
	}
	if v := strings.TrimSpace(f.Query); v != "" {
		like := "%" + v + "%"
		conds = append(conds, "(summary LIKE ? OR detail_json LIKE ? OR target LIKE ?)")
		args = append(args, like, like, like)
	}
	if !f.Since.IsZero() {
		conds = append(conds, "ts >= ?")
		args = append(args, f.Since.UTC().Format(time.RFC3339Nano))
	}
	where := ""
	if len(conds) > 0 {
		where = "WHERE " + strings.Join(conds, " AND ")
	}
	args = append(args, limit)
	rows, err := s.db.Query(
		`SELECT seq, trace_id, parent_trace_id, root_trace_id, category, action,
		        channel, actor_id, actor_name, target, status,
		        duration_ms, summary, detail_json, ts
		 FROM audit_logs `+where+` ORDER BY seq DESC LIMIT ?`,
		args...,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return scanSQLiteAuditEvents(rows)
}

func (s *sqliteStore) GetAuditTrace(traceID string) (*AuditTrace, error) {
	if traceID == "" {
		return nil, nil
	}
	root := traceID
	var found string
	if err := s.db.QueryRow(`SELECT root_trace_id FROM audit_turns WHERE trace_id = ? LIMIT 1`, traceID).Scan(&found); err == nil && found != "" {
		root = found
	} else if err := s.db.QueryRow(`SELECT root_trace_id FROM audit_tool_calls WHERE trace_id = ? AND root_trace_id != '' LIMIT 1`, traceID).Scan(&found); err == nil && found != "" {
		root = found
	} else if err := s.db.QueryRow(`SELECT root_trace_id FROM audit_logs WHERE trace_id = ? AND root_trace_id != '' LIMIT 1`, traceID).Scan(&found); err == nil && found != "" {
		root = found
	}

	turnRows, err := s.db.Query(
		`SELECT trace_id, parent_trace_id, root_trace_id, kind, source, trigger_kind,
		        channel, actor_id, actor_name, is_master, trigger_event_ids, trigger_summary,
		        model, status, error_text, steps, tool_count, tools_json, sent_count,
		        prompt_tokens, cached_tokens, completion_tokens, total_tokens,
		        llm_ms, tool_ms, elapsed_ms, thought, meta_json, started_at, ended_at
		 FROM audit_turns
		 WHERE root_trace_id = ? OR trace_id = ?
		 ORDER BY started_at ASC`,
		root, traceID,
	)
	if err != nil {
		return nil, err
	}
	turns, err := scanSQLiteAuditTurns(turnRows)
	turnRows.Close()
	if err != nil {
		return nil, err
	}

	toolRows, err := s.db.Query(
		`SELECT seq, trace_id, root_trace_id, runner, step, call_index, tool_call_id,
		        tool_name, resolved_tool, tool_group, channel, actor_id, actor_name, is_master,
		        arguments_json, output_text, output_bytes, media_json,
		        status, is_error, end_turn, concurrent, duration_ms, started_at
		 FROM audit_tool_calls
		 WHERE root_trace_id = ? OR trace_id = ?
		 ORDER BY started_at ASC, step ASC, call_index ASC, seq ASC`,
		root, traceID,
	)
	if err != nil {
		return nil, err
	}
	tools, err := scanSQLiteAuditToolCalls(toolRows)
	toolRows.Close()
	if err != nil {
		return nil, err
	}

	evRows, err := s.db.Query(
		`SELECT seq, trace_id, parent_trace_id, root_trace_id, category, action,
		        channel, actor_id, actor_name, target, status,
		        duration_ms, summary, detail_json, ts
		 FROM audit_logs
		 WHERE root_trace_id = ? OR trace_id = ?
		 ORDER BY ts ASC, seq ASC`,
		root, traceID,
	)
	if err != nil {
		return nil, err
	}
	events, err := scanSQLiteAuditEvents(evRows)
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

func (s *sqliteStore) AuditStats(since time.Time) (AuditStats, error) {
	stats := AuditStats{Since: since}
	sinceArg := ""
	if !since.IsZero() {
		sinceArg = since.UTC().Format(time.RFC3339Nano)
	}

	turnWhere := ""
	var turnArgs []any
	if sinceArg != "" {
		turnWhere = "WHERE started_at >= ?"
		turnArgs = append(turnArgs, sinceArg)
	}
	if err := s.db.QueryRow(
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

	if err := s.db.QueryRow(
		`SELECT COUNT(*), COALESCE(SUM(CASE WHEN is_error = 1 OR status = 'error' THEN 1 ELSE 0 END), 0)
		 FROM audit_tool_calls `+turnWhere,
		turnArgs...,
	).Scan(&stats.ToolCallCount, &stats.ToolErrorCount); err != nil {
		return stats, err
	}

	evWhere := ""
	var evArgs []any
	if sinceArg != "" {
		evWhere = "WHERE ts >= ?"
		evArgs = append(evArgs, sinceArg)
	}
	if err := s.db.QueryRow(
		`SELECT COUNT(*), COALESCE(SUM(CASE WHEN status = 'error' OR status = 'denied' THEN 1 ELSE 0 END), 0)
		 FROM audit_logs `+evWhere,
		evArgs...,
	).Scan(&stats.EventCount, &stats.EventErrorCount); err != nil {
		return stats, err
	}

	tRows, err := s.db.Query(
		`SELECT resolved_tool,
		        COUNT(*) AS cnt,
		        COALESCE(SUM(CASE WHEN is_error = 1 OR status = 'error' THEN 1 ELSE 0 END), 0) AS errs,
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

	cRows, err := s.db.Query(
		`SELECT category,
		        COUNT(*) AS cnt,
		        COALESCE(SUM(CASE WHEN status = 'error' OR status = 'denied' THEN 1 ELSE 0 END), 0) AS errs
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

func (s *sqliteStore) PruneAuditBefore(cutoff time.Time) (int64, error) {
	cut := cutoff.UTC().Format(time.RFC3339Nano)
	var total int64
	for _, q := range []string{
		`DELETE FROM audit_tool_calls WHERE started_at < ?`,
		`DELETE FROM audit_logs WHERE ts < ?`,
		`DELETE FROM audit_turns WHERE started_at < ?`,
	} {
		res, err := s.db.Exec(q, cut)
		if err != nil {
			return total, err
		}
		if n, err := res.RowsAffected(); err == nil {
			total += n
		}
	}
	return total, nil
}
