package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/memory"
)

func auditCmd(args []string) {
	if len(args) == 0 {
		printAuditUsage()
		os.Exit(1)
	}
	sub := args[0]
	fs := flag.NewFlagSet("audit "+sub, flag.ExitOnError)
	cfgPath := fs.String("config", "data/yuebai/config.yaml", "path to config.yaml")
	channel := fs.String("channel", "", "filter by channel")
	status := fs.String("status", "", "filter by status (ok|error|denied|skipped|silent|handoff|running|blocked)")
	source := fs.String("source", "", "filter turns by source (qq|wake|job|memory|cli|sensor:*)")
	kind := fs.String("kind", "", "filter turns by kind (turn|subtask|slash|glance)")
	tool := fs.String("tool", "", "filter tool calls by tool name or substring")
	category := fs.String("category", "", "filter events by category (system|guard|llm|turn|job|slash|sensor|wake|meme|channel)")
	action := fs.String("action", "", "filter events by action")
	traceID := fs.String("trace", "", "filter by trace_id")
	idFlag := fs.String("id", "", "trace_id for `audit trace`")
	rootID := fs.String("root", "", "filter by root_trace_id")
	query := fs.String("query", "", "substring filter on arguments/output/summary/detail")
	sinceStr := fs.String("since", "", "start time window (e.g. 24h, 7d, 2026-12-24, RFC3339)")
	limit := fs.Int("limit", 30, "max rows to return")
	days := fs.Int("days", 0, "retention days for `audit prune` (defaults to config audit.retention_days)")
	full := fs.Bool("full", false, "print full tool arguments/outputs/details instead of compact previews")
	asJSON := fs.Bool("json", false, "output raw JSON")
	_ = fs.Parse(args[1:])

	cfg, err := config.Load(*cfgPath)
	if err != nil {
		fmt.Fprintf(os.Stderr, "load config failed: %v\n", err)
		os.Exit(1)
	}
	store, err := openMemoryStore(cfg, nil)
	if err != nil {
		fmt.Fprintf(os.Stderr, "open store failed: %v\n", err)
		os.Exit(1)
	}
	defer store.Close()

	loc := cfg.Location()
	since, err := parseSinceFlag(*sinceStr, loc)
	if err != nil {
		fmt.Fprintf(os.Stderr, "invalid -since %q: %v\n", *sinceStr, err)
		os.Exit(1)
	}

	switch sub {
	case "stats":
		st, err := store.AuditStats(since)
		if err != nil {
			fmt.Fprintf(os.Stderr, "audit stats failed: %v\n", err)
			os.Exit(1)
		}
		if *asJSON {
			printJSON(st)
			return
		}
		win := "all time"
		if !since.IsZero() {
			win = "since " + since.In(loc).Format("2006-01-02 15:04:05")
		}
		cachePct := 0.0
		if st.PromptTokens > 0 {
			cachePct = float64(st.CachedTokens) * 100 / float64(st.PromptTokens)
		}
		fmt.Printf("=== Audit Stats (%s | backend=%s) ===\n", win, store.ReadBackend())
		fmt.Printf("Turns:      %d (errors=%d) | Tokens: total=%d prompt=%d cached=%d (%.1f%%)\n",
			st.TurnCount, st.TurnErrorCount, st.TotalTokens, st.PromptTokens, st.CachedTokens, cachePct)
		fmt.Printf("Tool Calls: %d (errors=%d)\n", st.ToolCallCount, st.ToolErrorCount)
		fmt.Printf("Events:     %d (errors/denied=%d)\n", st.EventCount, st.EventErrorCount)
		if len(st.TopTools) > 0 {
			fmt.Println("\nTop Tools:")
			for _, ts := range st.TopTools {
				fmt.Printf("  %-32s calls=%-5d errors=%-4d avg=%dms\n", ts.Tool, ts.Calls, ts.Errors, ts.AvgMs)
			}
		}
		if len(st.Categories) > 0 {
			fmt.Println("\nEvent Categories:")
			for _, cs := range st.Categories {
				fmt.Printf("  %-14s events=%-6d errors/denied=%d\n", cs.Category, cs.Events, cs.Errors)
			}
		}

	case "turns":
		rows, err := store.QueryAuditTurns(memory.AuditTurnFilter{
			Channel:     *channel,
			Status:      *status,
			Source:      *source,
			Kind:        *kind,
			RootTraceID: *rootID,
			Since:       since,
			Limit:       *limit,
		})
		if err != nil {
			fmt.Fprintf(os.Stderr, "query turns failed: %v\n", err)
			os.Exit(1)
		}
		if *asJSON {
			printJSON(rows)
			return
		}
		fmt.Printf("=== Audit Turns (%d) ===\n", len(rows))
		for _, t := range rows {
			fmt.Printf("[%s] %-7s %-7s trace=%s", t.StartedAt.In(loc).Format("01-02 15:04:05"), t.Kind, t.Status, t.TraceID)
			if t.ParentTraceID != "" {
				fmt.Printf(" parent=%s", t.ParentTraceID)
			}
			fmt.Printf("\n  ch=%s src=%s/%s actor=%s(%s) model=%s steps=%d tools=%d sent=%d elapsed=%dms (llm=%dms tool=%dms) tokens=%d\n",
				t.Channel, t.Source, t.TriggerKind, t.ActorName, t.ActorID, t.Model,
				t.Steps, t.ToolCount, t.SentCount, t.ElapsedMs, t.LLMMs, t.ToolMs, t.TotalTokens)
			if t.ToolsJSON != "" && t.ToolsJSON != "[]" {
				fmt.Printf("  called: %s\n", t.ToolsJSON)
			}
			if t.TriggerSummary != "" {
				fmt.Printf("  trigger: %s\n", compactPreview(t.TriggerSummary, 160, *full))
			}
			if t.ErrorText != "" {
				fmt.Printf("  error: %s\n", compactPreview(t.ErrorText, 240, *full))
			} else if t.Thought != "" {
				fmt.Printf("  thought: %s\n", compactPreview(t.Thought, 160, *full))
			}
		}

	case "tools":
		rows, err := store.QueryAuditToolCalls(memory.AuditToolCallFilter{
			TraceID:     *traceID,
			RootTraceID: *rootID,
			Tool:        *tool,
			Channel:     *channel,
			Status:      *status,
			Query:       *query,
			Since:       since,
			Limit:       *limit,
		})
		if err != nil {
			fmt.Fprintf(os.Stderr, "query tool calls failed: %v\n", err)
			os.Exit(1)
		}
		if *asJSON {
			printJSON(rows)
			return
		}
		fmt.Printf("=== Audit Tool Calls (%d) ===\n", len(rows))
		for _, c := range rows {
			name := c.ResolvedTool
			if c.ToolName != c.ResolvedTool {
				name = fmt.Sprintf("%s (%s)", c.ResolvedTool, c.ToolName)
			}
			fmt.Printf("#%d [%s] %-7s %s [%s/%s s%d.#%d %dms] trace=%s ch=%s actor=%s\n",
				c.Seq, c.StartedAt.In(loc).Format("01-02 15:04:05"), c.Status, name,
				c.Runner, c.ToolGroup, c.Step, c.CallIndex, c.DurationMs, c.TraceID, c.Channel, c.ActorName)
			fmt.Printf("  args: %s\n", compactPreview(c.ArgumentsJSON, 220, *full))
			if c.OutputText != "" {
				fmt.Printf("  out(%dB): %s\n", c.OutputBytes, compactPreview(c.OutputText, 220, *full))
			}
			if c.MediaJSON != "" && c.MediaJSON != "[]" {
				fmt.Printf("  media: %s\n", c.MediaJSON)
			}
		}

	case "events":
		rows, err := store.QueryAuditEvents(memory.AuditEventFilter{
			TraceID:     *traceID,
			RootTraceID: *rootID,
			Category:    *category,
			Action:      *action,
			Channel:     *channel,
			Status:      *status,
			Query:       *query,
			Since:       since,
			Limit:       *limit,
		})
		if err != nil {
			fmt.Fprintf(os.Stderr, "query audit events failed: %v\n", err)
			os.Exit(1)
		}
		if *asJSON {
			printJSON(rows)
			return
		}
		fmt.Printf("=== Audit Events (%d) ===\n", len(rows))
		for _, e := range rows {
			fmt.Printf("#%d [%s] %-7s %s/%s target=%s ch=%s dur=%dms trace=%s\n",
				e.Seq, e.Timestamp.In(loc).Format("01-02 15:04:05"), e.Status,
				e.Category, e.Action, e.Target, e.Channel, e.DurationMs, e.TraceID)
			if e.Summary != "" {
				fmt.Printf("  summary: %s\n", compactPreview(e.Summary, 220, *full))
			}
			if *full && e.DetailJSON != "" && e.DetailJSON != "{}" {
				fmt.Printf("  detail: %s\n", e.DetailJSON)
			}
		}

	case "trace":
		target := strings.TrimSpace(*idFlag)
		if target == "" {
			target = strings.TrimSpace(*traceID)
		}
		if target == "" && fs.NArg() > 0 {
			target = strings.TrimSpace(fs.Arg(0))
		}
		if target == "" {
			fmt.Fprintln(os.Stderr, "audit trace requires -id <trace_id>")
			os.Exit(1)
		}
		tr, err := store.GetAuditTrace(target)
		if err != nil {
			fmt.Fprintf(os.Stderr, "get audit trace failed: %v\n", err)
			os.Exit(1)
		}
		if *asJSON {
			printJSON(tr)
			return
		}
		printTraceTimeline(tr, loc, *full)

	case "prune":
		keepDays := *days
		if keepDays <= 0 {
			keepDays = cfg.Audit.RetentionDays
		}
		if keepDays <= 0 {
			fmt.Fprintln(os.Stderr, "prune requires -days > 0 (or audit.retention_days > 0 in config)")
			os.Exit(1)
		}
		cutoff := time.Now().UTC().AddDate(0, 0, -keepDays)
		removed, err := store.PruneAuditBefore(cutoff)
		if err != nil {
			fmt.Fprintf(os.Stderr, "prune audit failed: %v\n", err)
			os.Exit(1)
		}
		fmt.Printf("Pruned %d audit row(s) older than %d days (before %s)\n", removed, keepDays, cutoff.In(loc).Format("2006-01-02 15:04:05"))

	default:
		printAuditUsage()
		os.Exit(1)
	}
}

func printAuditUsage() {
	fmt.Fprintln(os.Stderr, "Usage: albedo audit <stats|turns|tools|events|trace|prune> -config data/yuebai/config.yaml [flags]")
	fmt.Fprintln(os.Stderr, "  stats   Aggregate counts, token usage, top tools, and subsystem categories")
	fmt.Fprintln(os.Stderr, "  turns   List agent turns, subtasks, and slash fast-path executions")
	fmt.Fprintln(os.Stderr, "  tools   Search historical tool calls (arguments, outputs, latency, errors)")
	fmt.Fprintln(os.Stderr, "  events  Search project-wide subsystem audit events (guard, llm, job, sensor, wake, meme, channel, system)")
	fmt.Fprintln(os.Stderr, "  trace   Replay a full correlated causal timeline by -id <trace_id>")
	fmt.Fprintln(os.Stderr, "  prune   Delete audit rows older than -days N")
}

func printTraceTimeline(tr *memory.AuditTrace, loc *time.Location, full bool) {
	if tr == nil || (len(tr.Turns) == 0 && len(tr.ToolCalls) == 0 && len(tr.Events) == 0) {
		fmt.Println("No audit records found for trace.")
		return
	}
	fmt.Printf("=== Audit Trace Replay: query=%s | root=%s ===\n", tr.TraceID, tr.RootTraceID)
	fmt.Printf("Turns=%d | ToolCalls=%d | Events=%d\n\n", len(tr.Turns), len(tr.ToolCalls), len(tr.Events))

	type item struct {
		ts    time.Time
		order int
		lines []string
	}
	var items []item
	for _, t := range tr.Turns {
		lines := []string{
			fmt.Sprintf("[%s] TURN %-7s %-7s trace=%s parent=%s ch=%s model=%s steps=%d tools=%d sent=%d elapsed=%dms tokens=%d",
				t.StartedAt.In(loc).Format("01-02 15:04:05.000"), t.Kind, t.Status, t.TraceID, t.ParentTraceID,
				t.Channel, t.Model, t.Steps, t.ToolCount, t.SentCount, t.ElapsedMs, t.TotalTokens),
		}
		if t.TriggerSummary != "" {
			lines = append(lines, "  trigger: "+compactPreview(t.TriggerSummary, 200, full))
		}
		if t.ErrorText != "" {
			lines = append(lines, "  error: "+compactPreview(t.ErrorText, 240, full))
		} else if t.Thought != "" {
			lines = append(lines, "  thought: "+compactPreview(t.Thought, 200, full))
		}
		items = append(items, item{ts: t.StartedAt, order: 0, lines: lines})
	}
	for _, e := range tr.Events {
		lines := []string{
			fmt.Sprintf("[%s] EVENT %-7s %s/%s trace=%s target=%s dur=%dms | %s",
				e.Timestamp.In(loc).Format("01-02 15:04:05.000"), e.Status, e.Category, e.Action,
				e.TraceID, e.Target, e.DurationMs, compactPreview(e.Summary, 180, full)),
		}
		if full && e.DetailJSON != "" && e.DetailJSON != "{}" {
			lines = append(lines, "  detail: "+e.DetailJSON)
		}
		items = append(items, item{ts: e.Timestamp, order: 1, lines: lines})
	}
	for _, c := range tr.ToolCalls {
		name := c.ResolvedTool
		if c.ToolName != c.ResolvedTool {
			name = fmt.Sprintf("%s (%s)", c.ResolvedTool, c.ToolName)
		}
		lines := []string{
			fmt.Sprintf("[%s] TOOL  %-7s %s [%s/%s s%d.#%d %dms] trace=%s",
				c.StartedAt.In(loc).Format("01-02 15:04:05.000"), c.Status, name,
				c.Runner, c.ToolGroup, c.Step, c.CallIndex, c.DurationMs, c.TraceID),
			"  args: " + compactPreview(c.ArgumentsJSON, 220, full),
		}
		if c.OutputText != "" {
			lines = append(lines, fmt.Sprintf("  out(%dB): %s", c.OutputBytes, compactPreview(c.OutputText, 220, full)))
		}
		if c.MediaJSON != "" && c.MediaJSON != "[]" {
			lines = append(lines, "  media: "+c.MediaJSON)
		}
		items = append(items, item{ts: c.StartedAt, order: 2, lines: lines})
	}

	sort.SliceStable(items, func(i, j int) bool {
		if !items[i].ts.Equal(items[j].ts) {
			return items[i].ts.Before(items[j].ts)
		}
		return items[i].order < items[j].order
	})
	for _, it := range items {
		for _, ln := range it.lines {
			fmt.Println(ln)
		}
	}
}

func parseSinceFlag(raw string, loc *time.Location) (time.Time, error) {
	s := strings.TrimSpace(raw)
	if s == "" {
		return time.Time{}, nil
	}
	if strings.HasSuffix(s, "d") {
		if n, err := strconv.Atoi(strings.TrimSuffix(s, "d")); err == nil && n > 0 {
			return time.Now().UTC().AddDate(0, 0, -n), nil
		}
	}
	if d, err := time.ParseDuration(s); err == nil && d > 0 {
		return time.Now().UTC().Add(-d), nil
	}
	for _, layout := range []string{time.RFC3339, "2006-01-02 15:04:05", "2006-01-02 15:04", "2006-01-02"} {
		if t, err := time.ParseInLocation(layout, s, loc); err == nil {
			return t.UTC(), nil
		}
	}
	return time.Time{}, fmt.Errorf("expected duration (24h/7d) or timestamp (YYYY-MM-DD / RFC3339)")
}

func compactPreview(s string, maxRunes int, full bool) string {
	if full {
		return s
	}
	s = strings.TrimSpace(strings.ReplaceAll(strings.ReplaceAll(s, "\r\n", " "), "\n", " "))
	r := []rune(s)
	if len(r) <= maxRunes {
		return s
	}
	return string(r[:maxRunes]) + "..."
}

func printJSON(v any) {
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	_ = enc.Encode(v)
}
