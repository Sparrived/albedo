package core

import (
	"context"
	"encoding/json"
	"fmt"
	"sync"

	"github.com/Sparrived/albedo/internal/llm"
)

// ToolResult is returned by a Tool execution.
type ToolResult struct {
	Output     string
	ImagePaths []string // optional local image paths to attach into the next vision round
	AudioPaths []string // optional local audio paths to attach into the next audio-capable round
	IsError    bool
	EndTurn    bool // true when this tool cleanly concludes the turn if no other work remains in the round
}

// TurnContext gives a Tool access to the current turn's trigger context.
type TurnContext struct {
	Being            *Being
	TriggerChannel   string
	TriggerActor     string
	TriggerActorID   string
	TriggerIsMaster  bool     // strictly true only when every triggering event in the batch came from Master
	DirectTrigger    bool     // true when replying inside a direct or active conversation on TriggerChannel
	AddressedTurn    bool     // true when at least one triggering event explicitly addressed the being
	PartnerTurn      bool     // true when addressed OR continuing with an active conversation partner
	TriggerActors    []string // human actor IDs in the triggering batch
	BotOnlyTurn      bool     // true when the turn was triggered exclusively by another bot
	TriggerEventID   string
	SentCount        int
}

// Tool is a single callable capability exposed to the LLM.
type Tool interface {
	Definition() llm.ToolDefinition
	Execute(ctx context.Context, tc *TurnContext, rawArgs json.RawMessage) ToolResult
}

// ToolRegistry holds registered tools by name.
type ToolRegistry struct {
	mu    sync.RWMutex
	order []string
	tools map[string]Tool
}

// NewToolRegistry creates an empty ToolRegistry.
func NewToolRegistry() *ToolRegistry {
	return &ToolRegistry{tools: make(map[string]Tool)}
}

// Register adds or replaces a tool by its function name.
func (r *ToolRegistry) Register(t Tool) {
	name := t.Definition().Function.Name
	r.mu.Lock()
	defer r.mu.Unlock()
	if _, exists := r.tools[name]; !exists {
		r.order = append(r.order, name)
	}
	r.tools[name] = t
}

// Definitions returns OpenAI tool definitions in registration order.
func (r *ToolRegistry) Definitions() []llm.ToolDefinition {
	r.mu.RLock()
	defer r.mu.RUnlock()
	defs := make([]llm.ToolDefinition, 0, len(r.order))
	for _, name := range r.order {
		defs = append(defs, r.tools[name].Definition())
	}
	return defs
}

// Execute invokes a registered tool by name.
func (r *ToolRegistry) Execute(ctx context.Context, tc *TurnContext, name string, rawArgs string) ToolResult {
	r.mu.RLock()
	t, ok := r.tools[name]
	r.mu.RUnlock()
	if !ok {
		return ToolResult{Output: fmt.Sprintf("error: unknown tool %q", name), IsError: true}
	}
	args := json.RawMessage(rawArgs)
	if len(args) == 0 {
		args = json.RawMessage("{}")
	}
	return t.Execute(ctx, tc, args)
}
