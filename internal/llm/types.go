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

// ContentPart represents a multimodal content block (text, image_url, input_audio, or input_video).
type ContentPart struct {
	Type       string      `json:"type"`
	Text       string      `json:"text,omitempty"`
	ImageURL   *ImageURL   `json:"image_url,omitempty"`
	InputAudio *InputAudio `json:"input_audio,omitempty"`
	InputVideo *InputVideo `json:"input_video,omitempty"`
}

// ImageURL wraps an image URL or local file path (auto-inlined as data URL by Client).
type ImageURL struct {
	URL string `json:"url"`
}

// InputAudio wraps base64 audio bytes or a local file path (auto-inlined by Client).
type InputAudio struct {
	Data   string `json:"data"`
	Format string `json:"format"` // "wav" or "mp3"
}

// InputVideo wraps a local MP4 file path (auto-inlined by Client).
type InputVideo struct {
	Data string `json:"data"`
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
	Model          string
	SystemPrompt   string
	Messages       []Message
	Tools          []ToolDefinition
	ToolChoice     any    // nil, "auto", "none"
	PromptCacheKey string // optional sticky session / prompt-cache affinity key sent via HTTP headers
	OnDelta        func(string)
}

// PromptTokensDetails holds OpenAI/Gemini-style prompt cache breakdown.
type PromptTokensDetails struct {
	CachedTokens int `json:"cached_tokens"`
}

// Usage captures token accounting (including prompt cache hits) from upstream.
type Usage struct {
	PromptTokens         int                  `json:"prompt_tokens"`
	CompletionTokens     int                  `json:"completion_tokens"`
	TotalTokens          int                  `json:"total_tokens"`
	CachedTokens         int                  `json:"cached_tokens,omitempty"`
	PromptCacheHitTokens int                  `json:"prompt_cache_hit_tokens,omitempty"`
	CacheReadInputTokens int                  `json:"cache_read_input_tokens,omitempty"`
	PromptTokensDetails  *PromptTokensDetails `json:"prompt_tokens_details,omitempty"`
}

// CachedPromptTokens returns cached prompt tokens across OpenAI/Gemini/DeepSeek/Anthropic schemas.
func (u Usage) CachedPromptTokens() int {
	if u.PromptTokensDetails != nil && u.PromptTokensDetails.CachedTokens > 0 {
		return u.PromptTokensDetails.CachedTokens
	}
	if u.PromptCacheHitTokens > 0 {
		return u.PromptCacheHitTokens
	}
	if u.CacheReadInputTokens > 0 {
		return u.CacheReadInputTokens
	}
	return u.CachedTokens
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
	Model          string
	Prompt         string
	ReferencePaths []string
	Size           string // optional: e.g. "auto", "1024x1024", "1536x1024", "1024x1536", "2K", "4K"
	Quality        string // optional: e.g. "low", "medium", "high", "auto"
}

// ImageResult returns generated image bytes and detected MIME type.
type ImageResult struct {
	Bytes          []byte
	MimeType       string
	Endpoint       string
	UpstreamMs     float64
	ParamsFallback bool // true when upstream rejected size/quality with 400/422 and we fell back to defaults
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
