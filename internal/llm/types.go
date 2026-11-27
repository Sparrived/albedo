package llm

import (
	"context"
	"encoding/json"
	"fmt"
)

// Provider is the minimal LLM boundary used by the Agent Loop and tools.
type Provider interface {
	Chat(ctx context.Context, req ChatRequest) (*ChatResult, error)
	GenerateImage(ctx context.Context, req ImageRequest) (*ImageResult, error)
}

// Message represents one OpenAI-compatible chat message.
type Message struct {
	Role       string          `json:"role"`
	Content    any             `json:"content,omitempty"` // string or []ContentPart
	ToolCalls  []WireToolCall  `json:"tool_calls,omitempty"`
	ToolCallID string          `json:"tool_call_id,omitempty"`
	Name       string          `json:"name,omitempty"`
}

// ContentPart represents a multimodal content block (text or image_url).
type ContentPart struct {
	Type     string    `json:"type"`
	Text     string    `json:"text,omitempty"`
	ImageURL *ImageURL `json:"image_url,omitempty"`
}

// ImageURL wraps an image URL or local file path (auto-inlined as data URL by Client).
type ImageURL struct {
	URL string `json:"url"`
}

// ToolDefinition declares an OpenAI function tool.
type ToolDefinition struct {
	Type     string       `json:"type"`
	Function ToolFunction `json:"function"`
}

// ToolFunction describes a callable tool's name, description, and JSON Schema parameters.
type ToolFunction struct {
	Name        string         `json:"name"`
	Description string         `json:"description"`
	Parameters  map[string]any `json:"parameters"`
}

// WireToolCall is the assistant-side OpenAI tool_calls wire item.
type WireToolCall struct {
	ID       string           `json:"id"`
	Type     string           `json:"type"`
	Function WireToolFunction `json:"function"`
}

// WireToolFunction holds function name and raw JSON arguments on the wire.
type WireToolFunction struct {
	Name      string `json:"name"`
	Arguments string `json:"arguments"`
}

// ToolCall is the normalized tool call returned from a completion.
type ToolCall struct {
	ID        string
	Type      string
	Name      string
	Arguments string
}

// ToWire converts a ToolCall back into OpenAI assistant message format.
func (tc ToolCall) ToWire() WireToolCall {
	typ := tc.Type
	if typ == "" {
		typ = "function"
	}
	return WireToolCall{
		ID:   tc.ID,
		Type: typ,
		Function: WireToolFunction{
			Name:      tc.Name,
			Arguments: tc.Arguments,
		},
	}
}

// ChatRequest asks AMKR to run one completion round for a task name.
type ChatRequest struct {
	Model        string
	SystemPrompt string
	Messages     []Message
	Tools        []ToolDefinition
	ToolChoice   any // nil, "auto", "none"
	OnDelta      func(string)
}

// Usage captures token accounting from upstream.
type Usage struct {
	PromptTokens     int `json:"prompt_tokens"`
	CompletionTokens int `json:"completion_tokens"`
	TotalTokens      int `json:"total_tokens"`
}

// ChatResult is the aggregated outcome of one completion round.
type ChatResult struct {
	Content          string
	ReasoningContent string
	ToolCalls        []ToolCall
	FinishReason     string
	Usage            Usage
	RawUsage         json.RawMessage
	UpstreamMs       float64
	Path             string // "sse" | "json"
}

// ImageRequest asks AMKR to generate or edit an image.
type ImageRequest struct {
	Model           string
	Prompt          string
	ReferencePaths  []string
}

// ImageResult returns generated image bytes and detected MIME type.
type ImageResult struct {
	Bytes      []byte
	MimeType   string
	Endpoint   string
	UpstreamMs float64
}

// Error classifies upstream LLM transport and policy failures.
type Error struct {
	Code       string
	Message    string
	StatusCode int
	Retryable  bool
}

func (e *Error) Error() string {
	if e.StatusCode > 0 {
		return fmt.Sprintf("llm %s (HTTP %d): %s", e.Code, e.StatusCode, e.Message)
	}
	return fmt.Sprintf("llm %s: %s", e.Code, e.Message)
}
