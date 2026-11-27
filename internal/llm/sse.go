package llm

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"sort"
	"strconv"
	"strings"
)

var contentPolicyMarkers = []string{
	"the prompt could not be submitted",
	"prompt contains sensitive words",
	"generative ai prohibited use policy",
}

func isContentPolicyBlock(text string) bool {
	normalized := strings.ToLower(strings.TrimSpace(text))
	if normalized == "" {
		return false
	}
	for _, marker := range contentPolicyMarkers {
		if strings.Contains(normalized, marker) {
			return true
		}
	}
	return false
}

func checkContentPolicy(content string) error {
	if !isContentPolicyBlock(content) {
		return nil
	}
	return &Error{
		Code:      "CONTENT_FILTERED",
		Message:   "upstream returned content policy refusal as normal content",
		Retryable: false,
	}
}

type toolCallEntry struct {
	id   string
	typ  string
	name string
	args string
}

type toolCallAccumulator map[int]*toolCallEntry

func (a toolCallAccumulator) merge(raw json.RawMessage) {
	if isNullJSON(raw) {
		return
	}
	var list []json.RawMessage
	if err := json.Unmarshal(raw, &list); err != nil {
		return
	}
	for pos, item := range list {
		var fields map[string]json.RawMessage
		if err := json.Unmarshal(item, &fields); err != nil {
			continue
		}
		idx := pos
		if rawIdx, ok := fields["index"]; ok {
			if parsed, ok := intValue(rawIdx); ok {
				idx = parsed
			}
		}
		entry := a[idx]
		if entry == nil {
			entry = &toolCallEntry{typ: "function"}
			a[idx] = entry
		}
		if id := stringField(fields["id"]); id != "" {
			entry.id = id
		}
		if typ := stringField(fields["type"]); typ != "" {
			entry.typ = typ
		}
		if fnRaw, ok := fields["function"]; ok {
			var fn map[string]json.RawMessage
			if err := json.Unmarshal(fnRaw, &fn); err == nil {
				entry.name += stringField(fn["name"])
				entry.args += stringField(fn["arguments"])
			}
		}
	}
}

func (a toolCallAccumulator) finalize() []ToolCall {
	calls := make([]ToolCall, 0, len(a))
	indexes := make([]int, 0, len(a))
	for idx := range a {
		indexes = append(indexes, idx)
	}
	sort.Ints(indexes)
	for _, idx := range indexes {
		e := a[idx]
		typ := e.typ
		if typ == "" {
			typ = "function"
		}
		calls = append(calls, ToolCall{
			ID:        e.id,
			Type:      typ,
			Name:      e.name,
			Arguments: e.args,
		})
	}
	return calls
}

type sseAggregator struct {
	content      strings.Builder
	reasoning    strings.Builder
	toolCalls    toolCallAccumulator
	finishReason string
	rawUsage     json.RawMessage
	onDelta      func(string)
	muted        bool
}

func aggregateSSE(reader io.Reader, onDelta func(string)) (*ChatResult, error) {
	acc := &sseAggregator{
		toolCalls:    toolCallAccumulator{},
		finishReason: "stop",
		onDelta:      onDelta,
	}
	br := bufio.NewReaderSize(reader, 64*1024)
	for {
		line, readErr := br.ReadString('\n')
		if len(line) > 0 {
			done, err := acc.consumeLine(line)
			if err != nil {
				return nil, err
			}
			if done {
				break
			}
		}
		if readErr != nil {
			if errors.Is(readErr, io.EOF) {
				break
			}
			return nil, readErr
		}
	}
	content := acc.content.String()
	if err := checkContentPolicy(content); err != nil {
		return nil, err
	}
	res := &ChatResult{
		Content:          content,
		ReasoningContent: acc.reasoning.String(),
		ToolCalls:        acc.toolCalls.finalize(),
		FinishReason:     acc.finishReason,
		RawUsage:         acc.rawUsage,
		Path:             "sse",
	}
	if len(acc.rawUsage) > 0 {
		_ = json.Unmarshal(acc.rawUsage, &res.Usage)
	}
	return res, nil
}

func (a *sseAggregator) consumeLine(line string) (bool, error) {
	line = strings.TrimSpace(line)
	if line == "" || strings.HasPrefix(line, ":") || strings.HasPrefix(line, "event:") || !strings.HasPrefix(line, "data:") {
		return false, nil
	}
	data := strings.TrimSpace(line[len("data:"):])
	if data == "" {
		return false, nil
	}
	if data == "[DONE]" {
		return true, nil
	}
	var frame map[string]json.RawMessage
	if err := json.Unmarshal([]byte(data), &frame); err != nil {
		// Skip malformed heartbeat or partial frame.
		return false, nil
	}
	if rawUsage := frame["usage"]; !isNullJSON(rawUsage) {
		var fields map[string]json.RawMessage
		if err := json.Unmarshal(rawUsage, &fields); err == nil && len(fields) > 0 {
			a.rawUsage = append(json.RawMessage(nil), rawUsage...)
		}
	}
	if rawErr := frame["error"]; !isNullJSON(rawErr) {
		var v any
		if err := json.Unmarshal(rawErr, &v); err == nil && truthyJSON(v) {
			return false, &Error{
				Code:      "STREAM_ERROR",
				Message:   extractErrorMessage(v),
				Retryable: true,
			}
		}
	}
	if rawChoices := frame["choices"]; !isNullJSON(rawChoices) {
		var choices []json.RawMessage
		if err := json.Unmarshal(rawChoices, &choices); err == nil {
			for _, item := range choices {
				var choice map[string]json.RawMessage
				if err := json.Unmarshal(item, &choice); err != nil {
					continue
				}
				if deltaRaw, ok := choice["delta"]; ok && !isNullJSON(deltaRaw) {
					var delta map[string]json.RawMessage
					if err := json.Unmarshal(deltaRaw, &delta); err == nil {
						if r := stringField(delta["reasoning_content"]); r != "" {
							a.reasoning.WriteString(r)
						}
						if c := stringField(delta["content"]); c != "" {
							a.content.WriteString(c)
							if a.onDelta != nil && !a.muted {
								if isContentPolicyBlock(a.content.String()) {
									a.muted = true
								} else {
									a.onDelta(c)
								}
							}
						}
						a.toolCalls.merge(delta["tool_calls"])
					}
				}
				if finish := scalarField(choice["finish_reason"]); finish != "" {
					a.finishReason = finish
				}
			}
		}
	}
	return false, nil
}

func parseJSONCompletion(raw []byte, statusCode int) (*ChatResult, error) {
	trimmed := bytes.TrimLeft(raw, " \t\r\n")
	if len(trimmed) == 0 || (trimmed[0] != '{' && trimmed[0] != '[') {
		return nil, &Error{
			Code:       "INVALID_RESPONSE",
			Message:    fmt.Sprintf("non-JSON response: %.200s", string(raw)),
			StatusCode: statusCode,
		}
	}
	var top map[string]json.RawMessage
	if err := json.Unmarshal(raw, &top); err != nil {
		return nil, &Error{Code: "INVALID_RESPONSE", Message: err.Error(), StatusCode: statusCode}
	}
	var choices []json.RawMessage
	if err := json.Unmarshal(top["choices"], &choices); err != nil || len(choices) == 0 {
		return nil, &Error{Code: "INVALID_RESPONSE", Message: "missing choices", StatusCode: statusCode}
	}
	var choice map[string]json.RawMessage
	if err := json.Unmarshal(choices[0], &choice); err != nil {
		return nil, &Error{Code: "INVALID_RESPONSE", Message: "invalid choice", StatusCode: statusCode}
	}
	var msg map[string]json.RawMessage
	if rawMsg, ok := choice["message"]; ok && !isNullJSON(rawMsg) {
		if err := json.Unmarshal(rawMsg, &msg); err != nil {
			return nil, &Error{Code: "INVALID_RESPONSE", Message: "invalid message", StatusCode: statusCode}
		}
	}
	content := stringField(msg["content"])
	if err := checkContentPolicy(content); err != nil {
		return nil, err
	}
	finish := scalarField(choice["finish_reason"])
	if finish == "" {
		finish = "stop"
	}
	res := &ChatResult{
		Content:          content,
		ReasoningContent: stringField(msg["reasoning_content"]),
		ToolCalls:        parseToolCallsJSON(msg["tool_calls"]),
		FinishReason:     finish,
		Path:             "json",
	}
	if rawUsage := top["usage"]; !isNullJSON(rawUsage) {
		res.RawUsage = append(json.RawMessage(nil), rawUsage...)
		_ = json.Unmarshal(rawUsage, &res.Usage)
	}
	return res, nil
}

func parseToolCallsJSON(raw json.RawMessage) []ToolCall {
	calls := make([]ToolCall, 0)
	if isNullJSON(raw) {
		return calls
	}
	var list []json.RawMessage
	if err := json.Unmarshal(raw, &list); err != nil {
		return calls
	}
	for _, item := range list {
		var fields map[string]json.RawMessage
		if err := json.Unmarshal(item, &fields); err != nil {
			continue
		}
		tc := ToolCall{ID: stringField(fields["id"]), Type: stringField(fields["type"])}
		if tc.Type == "" {
			tc.Type = "function"
		}
		if fnRaw, ok := fields["function"]; ok {
			var fn map[string]json.RawMessage
			if err := json.Unmarshal(fnRaw, &fn); err == nil {
				tc.Name = stringField(fn["name"])
				tc.Arguments = stringField(fn["arguments"])
			}
		}
		calls = append(calls, tc)
	}
	return calls
}

func isNullJSON(raw json.RawMessage) bool {
	trimmed := bytes.TrimSpace(raw)
	return len(trimmed) == 0 || bytes.Equal(trimmed, []byte("null"))
}

func stringField(raw json.RawMessage) string {
	if isNullJSON(raw) {
		return ""
	}
	var s string
	if err := json.Unmarshal(raw, &s); err == nil {
		return s
	}
	return ""
}

func scalarField(raw json.RawMessage) string {
	if s := stringField(raw); s != "" {
		return s
	}
	if isNullJSON(raw) {
		return ""
	}
	return strings.TrimSpace(string(raw))
}

func intValue(raw json.RawMessage) (int, bool) {
	var f float64
	if err := json.Unmarshal(raw, &f); err == nil {
		return int(f), true
	}
	var s string
	if err := json.Unmarshal(raw, &s); err == nil {
		if n, err := strconv.Atoi(strings.TrimSpace(s)); err == nil {
			return n, true
		}
	}
	return 0, false
}

func truthyJSON(v any) bool {
	switch x := v.(type) {
	case nil:
		return false
	case bool:
		return x
	case string:
		return strings.TrimSpace(x) != ""
	case map[string]any:
		return len(x) > 0
	case []any:
		return len(x) > 0
	default:
		return true
	}
}

func extractErrorMessage(v any) string {
	if m, ok := v.(map[string]any); ok {
		if msg, ok := m["message"]; ok && truthyJSON(msg) {
			return fmt.Sprint(msg)
		}
		if code, ok := m["code"]; ok && truthyJSON(code) {
			return fmt.Sprint(code)
		}
	}
	b, err := json.Marshal(v)
	if err != nil {
		return fmt.Sprint(v)
	}
	return string(b)
}
