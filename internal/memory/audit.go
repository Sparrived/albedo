package memory

import (
	"encoding/json"
	"regexp"
	"strings"
	"time"
	"unicode/utf8"
)

// AuditTurn captures the lifecycle, token usage, timing, and outcome of one agent turn,
// background subtask, slash fast-path execution, or ambient glance.
type AuditTurn struct {
	TraceID          string    `json:"trace_id"`
	ParentTraceID    string    `json:"parent_trace_id,omitempty"`
	RootTraceID      string    `json:"root_trace_id"`
	Kind             string    `json:"kind"` // "turn" | "subtask" | "slash" | "glance"
	Source           string    `json:"source,omitempty"`
	TriggerKind      string    `json:"trigger_kind,omitempty"`
	Channel          string    `json:"channel,omitempty"`
	ActorID          string    `json:"actor_id,omitempty"`
	ActorName        string    `json:"actor_name,omitempty"`
	IsMaster         bool      `json:"is_master"`
	TriggerEventIDs  string    `json:"trigger_event_ids"` // JSON array of event IDs
	TriggerSummary   string    `json:"trigger_summary,omitempty"`
	Model            string    `json:"model,omitempty"`
	Status           string    `json:"status"` // "running" | "ok" | "silent" | "handoff" | "error" | "skipped"
	ErrorText        string    `json:"error_text,omitempty"`
	Steps            int       `json:"steps"`
	ToolCount        int       `json:"tool_count"`
	ToolsJSON        string    `json:"tools_json"` // JSON array of called tool names
	SentCount        int       `json:"sent_count"`
	PromptTokens     int       `json:"prompt_tokens"`
	CachedTokens     int       `json:"cached_tokens"`
	CompletionTokens int       `json:"completion_tokens"`
	TotalTokens      int       `json:"total_tokens"`
	LLMMs            int64     `json:"llm_ms"`
	ToolMs           int64     `json:"tool_ms"`
	ElapsedMs        int64     `json:"elapsed_ms"`
	Thought          string    `json:"thought,omitempty"`
	MetaJSON         string    `json:"meta_json"` // JSON object
	StartedAt        time.Time `json:"started_at"`
	EndedAt          time.Time `json:"ended_at,omitempty"`
}

// AuditToolCall captures one individual tool invocation across main turns and background workers.
type AuditToolCall struct {
	Seq           int64     `json:"seq"`
	TraceID       string    `json:"trace_id"`
	RootTraceID   string    `json:"root_trace_id"`
	Runner        string    `json:"runner"` // "main" | "subtask"
	Step          int       `json:"step"`
	CallIndex     int       `json:"call_index"`
	ToolCallID    string    `json:"tool_call_id,omitempty"`
	ToolName      string    `json:"tool_name"`
	ResolvedTool  string    `json:"resolved_tool"`
	ToolGroup     string    `json:"tool_group,omitempty"`
	Channel       string    `json:"channel,omitempty"`
	ActorID       string    `json:"actor_id,omitempty"`
	ActorName     string    `json:"actor_name,omitempty"`
	IsMaster      bool      `json:"is_master"`
	ArgumentsJSON string    `json:"arguments_json"`
	OutputText    string    `json:"output_text,omitempty"`
	OutputBytes   int       `json:"output_bytes"`
	MediaJSON     string    `json:"media_json"` // JSON array of produced media descriptors
	Status        string    `json:"status"`     // "ok" | "error" | "blocked"
	IsError       bool      `json:"is_error"`
	EndTurn       bool      `json:"end_turn"`
	Concurrent    bool      `json:"concurrent"`
	DurationMs    int64     `json:"duration_ms"`
	StartedAt     time.Time `json:"started_at"`
}

// AuditEvent captures one structured subsystem audit log entry across the entire project.
type AuditEvent struct {
	Seq           int64     `json:"seq"`
	TraceID       string    `json:"trace_id,omitempty"`
	ParentTraceID string    `json:"parent_trace_id,omitempty"`
	RootTraceID   string    `json:"root_trace_id,omitempty"`
	Category      string    `json:"category"` // system | guard | llm | turn | job | slash | sensor | wake | meme | channel
	Action        string    `json:"action"`
	Channel       string    `json:"channel,omitempty"`
	ActorID       string    `json:"actor_id,omitempty"`
	ActorName     string    `json:"actor_name,omitempty"`
	Target        string    `json:"target,omitempty"`
	Status        string    `json:"status"` // ok | error | denied | skipped | fallback
	DurationMs    int64     `json:"duration_ms"`
	Summary       string    `json:"summary,omitempty"`
	DetailJSON    string    `json:"detail_json"` // JSON object
	Timestamp     time.Time `json:"ts"`
}

// AuditTurnFilter narrows QueryAuditTurns results.
type AuditTurnFilter struct {
	Channel     string
	Status      string
	Source      string
	Kind        string
	RootTraceID string
	Since       time.Time
	Limit       int
}

// AuditToolCallFilter narrows QueryAuditToolCalls results.
type AuditToolCallFilter struct {
	TraceID     string
	RootTraceID string
	Tool        string
	Channel     string
	Status      string
	Query       string
	Since       time.Time
	Limit       int
}

// AuditEventFilter narrows QueryAuditEvents results.
type AuditEventFilter struct {
	TraceID     string
	RootTraceID string
	Category    string
	Action      string
	Channel     string
	Status      string
	Query       string
	Since       time.Time
	Limit       int
}

// AuditTrace aggregates all correlated turns, tool calls, and subsystem events sharing a root trace.
type AuditTrace struct {
	TraceID     string          `json:"trace_id"`
	RootTraceID string          `json:"root_trace_id"`
	Turns       []AuditTurn     `json:"turns"`
	ToolCalls   []AuditToolCall `json:"tool_calls"`
	Events      []AuditEvent    `json:"events"`
}

// AuditToolStat summarizes call count, error count, and average latency for one tool.
type AuditToolStat struct {
	Tool       string `json:"tool"`
	Calls      int64  `json:"calls"`
	Errors     int64  `json:"errors"`
	AvgMs      int64  `json:"avg_ms"`
	TotalMs    int64  `json:"total_ms"`
}

// AuditCategoryStat summarizes event count and error count per subsystem category.
type AuditCategoryStat struct {
	Category string `json:"category"`
	Events   int64  `json:"events"`
	Errors   int64  `json:"errors"`
}

// AuditStats summarizes project-wide audit activity over a time window.
type AuditStats struct {
	Since           time.Time           `json:"since,omitempty"`
	TurnCount       int64               `json:"turn_count"`
	TurnErrorCount  int64               `json:"turn_error_count"`
	ToolCallCount   int64               `json:"tool_call_count"`
	ToolErrorCount  int64               `json:"tool_error_count"`
	EventCount      int64               `json:"event_count"`
	EventErrorCount int64               `json:"event_error_count"`
	PromptTokens    int64               `json:"prompt_tokens"`
	CachedTokens    int64               `json:"cached_tokens"`
	TotalTokens     int64               `json:"total_tokens"`
	TopTools        []AuditToolStat     `json:"top_tools"`
	Categories      []AuditCategoryStat `json:"categories"`
}

var (
	reBearerSecret = regexp.MustCompile(`(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}`)
	rePGPass       = regexp.MustCompile(`(?i)(postgres(?:ql)?://[^/\s:@]+:)([^@\s/]+)(@)`)
	reSKKey        = regexp.MustCompile(`\bsk-[A-Za-z0-9_-]{12,}\b`)
	reAuthHeader   = regexp.MustCompile(`(?i)(authorization["']?\s*[:=]\s*["']?)([^"'\r\n]+)`)
)

func isSensitiveAuditKey(key string) bool {
	k := strings.ToLower(strings.TrimSpace(key))
	if k == "" {
		return false
	}
	switch k {
	case "tokens", "total_tokens", "prompt_tokens", "cached_tokens",
		"completion_tokens", "max_tokens", "input_tokens", "output_tokens",
		"reasoning_tokens", "token_count":
		return false
	}
	if k == "token" || strings.HasSuffix(k, "_token") || strings.HasSuffix(k, "token") && k != "tokenizer" {
		return true
	}
	for _, pat := range []string{
		"secret", "password", "passwd", "api_key", "apikey",
		"authorization", "cookie", "private_key", "credential",
		"access_key", "dsn", "bearer",
	} {
		if strings.Contains(k, pat) {
			return true
		}
	}
	return false
}

// RedactText masks common bearer tokens, API keys, and DSN passwords inside free-form text.
func RedactText(s string) string {
	if s == "" {
		return ""
	}
	s = reBearerSecret.ReplaceAllString(s, `${1}[REDACTED]`)
	s = rePGPass.ReplaceAllString(s, `${1}[REDACTED]${3}`)
	s = reSKKey.ReplaceAllString(s, `sk-[REDACTED]`)
	s = reAuthHeader.ReplaceAllString(s, `${1}[REDACTED]`)
	return s
}

func redactAny(v any) any {
	switch x := v.(type) {
	case map[string]any:
		out := make(map[string]any, len(x))
		for k, val := range x {
			if isSensitiveAuditKey(k) {
				out[k] = "[REDACTED]"
			} else {
				out[k] = redactAny(val)
			}
		}
		return out
	case []any:
		out := make([]any, len(x))
		for i, val := range x {
			out[i] = redactAny(val)
		}
		return out
	case string:
		return RedactText(x)
	default:
		return v
	}
}

func cleanUTF8Audit(s string) string {
	if strings.IndexByte(s, 0) >= 0 {
		s = strings.ReplaceAll(s, "\x00", "")
	}
	if !utf8.ValidString(s) {
		s = strings.ToValidUTF8(s, "")
	}
	return s
}

func truncateUTF8Bytes(s string, maxBytes int) (string, bool) {
	s = cleanUTF8Audit(s)
	if maxBytes <= 0 || len(s) <= maxBytes {
		return s, false
	}
	cut := maxBytes
	for cut > 0 && !utf8.RuneStart(s[cut]) {
		cut--
	}
	return s[:cut], true
}

// SanitizeAuditText removes NUL/invalid UTF-8, redacts secrets, and bounds byte size.
func SanitizeAuditText(s string, maxBytes int) string {
	s = RedactText(cleanUTF8Audit(s))
	if maxBytes <= 0 {
		return s
	}
	out, truncated := truncateUTF8Bytes(s, maxBytes)
	if truncated {
		return out + "\n...(truncated)"
	}
	return out
}

// SanitizeAuditJSON redacts secrets inside a JSON string and guarantees valid bounded JSON output.
func SanitizeAuditJSON(raw string, maxBytes int, fallback string) string {
	if fallback == "" {
		fallback = "{}"
	}
	trimmed := strings.TrimSpace(cleanUTF8Audit(raw))
	if trimmed == "" {
		return fallback
	}
	var parsed any
	if err := json.Unmarshal([]byte(trimmed), &parsed); err != nil {
		if fallback == "[]" {
			return "[]"
		}
		preview := SanitizeAuditText(trimmed, minPositive(maxBytes, 1024))
		b, merr := json.Marshal(map[string]any{"_raw": preview})
		if merr != nil {
			return fallback
		}
		return string(b)
	}
	redacted := redactAny(parsed)
	encoded, err := json.Marshal(redacted)
	if err != nil {
		return fallback
	}
	if maxBytes > 0 && len(encoded) > maxBytes {
		if fallback == "[]" {
			// Preserve array type for JSON array columns.
			preview, _ := truncateUTF8Bytes(string(encoded), minPositive(maxBytes-64, 512))
			b, merr := json.Marshal([]string{"truncated:" + preview})
			if merr == nil {
				return string(b)
			}
			return "[]"
		}
		preview, _ := truncateUTF8Bytes(string(encoded), minPositive(maxBytes-64, 1024))
		b, merr := json.Marshal(map[string]any{
			"_truncated":     true,
			"original_bytes": len(encoded),
			"preview":        preview,
		})
		if merr == nil {
			return string(b)
		}
		return fallback
	}
	return string(encoded)
}

// SanitizeAuditRawArgs redacts secrets in raw tool arguments while preserving non-JSON payloads verbatim when invalid.
func SanitizeAuditRawArgs(raw string, maxBytes int) string {
	trimmed := strings.TrimSpace(cleanUTF8Audit(raw))
	if trimmed == "" {
		return "{}"
	}
	var parsed any
	if err := json.Unmarshal([]byte(trimmed), &parsed); err == nil {
		if b, merr := json.Marshal(redactAny(parsed)); merr == nil {
			trimmed = string(b)
		}
	} else {
		trimmed = RedactText(trimmed)
	}
	if maxBytes > 0 {
		out, truncated := truncateUTF8Bytes(trimmed, maxBytes)
		if truncated {
			return out + "...(truncated)"
		}
		return out
	}
	return trimmed
}

// EncodeAuditJSON serializes a Go value into redacted, bounded JSON text.
func EncodeAuditJSON(v any, maxBytes int, fallback string) string {
	if v == nil {
		if fallback != "" {
			return fallback
		}
		return "{}"
	}
	b, err := json.Marshal(v)
	if err != nil {
		if fallback != "" {
			return fallback
		}
		return "{}"
	}
	return SanitizeAuditJSON(string(b), maxBytes, fallback)
}

func minPositive(a, b int) int {
	if a <= 0 {
		return b
	}
	if b <= 0 || a < b {
		return a
	}
	return b
}

// UpsertAuditTurn inserts or updates one turn/subtask/slash/glance audit summary.
func (s *Store) UpsertAuditTurn(t AuditTurn) error {
	if s == nil || s.backend == nil || strings.TrimSpace(t.TraceID) == "" {
		return nil
	}
	if t.RootTraceID == "" {
		if t.ParentTraceID != "" {
			t.RootTraceID = t.ParentTraceID
		} else {
			t.RootTraceID = t.TraceID
		}
	}
	if t.Kind == "" {
		t.Kind = "turn"
	}
	if t.Status == "" {
		t.Status = "running"
	}
	if t.StartedAt.IsZero() {
		t.StartedAt = time.Now().UTC()
	}
	t.TriggerEventIDs = SanitizeAuditJSON(t.TriggerEventIDs, 8192, "[]")
	t.ToolsJSON = SanitizeAuditJSON(t.ToolsJSON, 8192, "[]")
	t.MetaJSON = SanitizeAuditJSON(t.MetaJSON, 8192, "{}")
	t.TriggerSummary = SanitizeAuditText(t.TriggerSummary, 2048)
	t.ErrorText = SanitizeAuditText(t.ErrorText, 2048)
	t.Thought = SanitizeAuditText(t.Thought, 4096)
	return s.backend.UpsertAuditTurn(t)
}

// AppendAuditToolCall records one individual tool invocation.
func (s *Store) AppendAuditToolCall(c AuditToolCall) error {
	if s == nil || s.backend == nil || strings.TrimSpace(c.ToolName) == "" {
		return nil
	}
	if c.RootTraceID == "" {
		c.RootTraceID = c.TraceID
	}
	if c.Runner == "" {
		c.Runner = "main"
	}
	if c.ResolvedTool == "" {
		c.ResolvedTool = c.ToolName
	}
	if c.Status == "" {
		if c.IsError {
			c.Status = "error"
		} else {
			c.Status = "ok"
		}
	}
	if c.StartedAt.IsZero() {
		c.StartedAt = time.Now().UTC()
	}
	c.MediaJSON = SanitizeAuditJSON(c.MediaJSON, 4096, "[]")
	c.ArgumentsJSON = cleanUTF8Audit(c.ArgumentsJSON)
	if strings.TrimSpace(c.ArgumentsJSON) == "" {
		c.ArgumentsJSON = "{}"
	}
	c.OutputText = cleanUTF8Audit(c.OutputText)
	return s.backend.AppendAuditToolCall(c)
}

// AppendAuditEvent records one project-wide structured audit event.
func (s *Store) AppendAuditEvent(e AuditEvent) error {
	if s == nil || s.backend == nil || strings.TrimSpace(e.Category) == "" || strings.TrimSpace(e.Action) == "" {
		return nil
	}
	if e.RootTraceID == "" {
		if e.ParentTraceID != "" {
			e.RootTraceID = e.ParentTraceID
		} else {
			e.RootTraceID = e.TraceID
		}
	}
	if e.Status == "" {
		e.Status = "ok"
	}
	if e.Timestamp.IsZero() {
		e.Timestamp = time.Now().UTC()
	}
	e.Summary = SanitizeAuditText(e.Summary, 2048)
	e.DetailJSON = SanitizeAuditJSON(e.DetailJSON, 8192, "{}")
	return s.backend.AppendAuditEvent(e)
}

// QueryAuditTurns lists recorded turns matching f, ordered newest first.
func (s *Store) QueryAuditTurns(f AuditTurnFilter) ([]AuditTurn, error) {
	if s == nil || s.backend == nil {
		return nil, nil
	}
	return s.backend.QueryAuditTurns(f)
}

// QueryAuditToolCalls lists recorded tool calls matching f, ordered newest first.
func (s *Store) QueryAuditToolCalls(f AuditToolCallFilter) ([]AuditToolCall, error) {
	if s == nil || s.backend == nil {
		return nil, nil
	}
	return s.backend.QueryAuditToolCalls(f)
}

// QueryAuditEvents lists recorded subsystem audit events matching f, ordered newest first.
func (s *Store) QueryAuditEvents(f AuditEventFilter) ([]AuditEvent, error) {
	if s == nil || s.backend == nil {
		return nil, nil
	}
	return s.backend.QueryAuditEvents(f)
}

// GetAuditTrace reconstructs the complete correlated causal chain for traceID.
func (s *Store) GetAuditTrace(traceID string) (*AuditTrace, error) {
	if s == nil || s.backend == nil {
		return nil, nil
	}
	return s.backend.GetAuditTrace(strings.TrimSpace(traceID))
}

// AuditStats computes aggregate counts, token totals, top tools, and category breakdowns since the given time.
func (s *Store) AuditStats(since time.Time) (AuditStats, error) {
	if s == nil || s.backend == nil {
		return AuditStats{Since: since}, nil
	}
	return s.backend.AuditStats(since)
}

// PruneAuditBefore deletes audit turns, tool calls, and events older than cutoff.
func (s *Store) PruneAuditBefore(cutoff time.Time) (int64, error) {
	if s == nil || s.backend == nil || cutoff.IsZero() {
		return 0, nil
	}
	return s.backend.PruneAuditBefore(cutoff)
}
