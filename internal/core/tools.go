package core

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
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
	Being           *Being
	TriggerChannel  string
	TriggerActor    string
	TriggerActorID  string
	TriggerIsMaster bool     // strictly true only when every triggering event in the batch came from Master
	DirectTrigger   bool     // true when replying inside a direct or active conversation on TriggerChannel
	ScheduledWake   bool     // true when triggered by an explicit self-scheduled wake (not idle wander)
	AddressedTurn   bool     // true when at least one triggering event explicitly addressed the being
	PartnerTurn     bool     // true when addressed OR continuing with an active conversation partner
	TriggerActors   []string // human actor IDs in the triggering batch
	BotOnlyTurn     bool     // true when the turn was triggered exclusively by another bot
	TriggerEventID  string
	TraceID         string
	RootTraceID     string
	Runner          string // "main" | "subtask"
	Step            int
	SentCount       int
	LoadedGroups    map[string]bool // deferred MCP/extension tool groups disclosed during this turn
	ExcludedTools   map[string]bool // optional tool names blocked in this turn (e.g. background workers)
	priorCalls      map[string]bool // attempted foreground calls, read-only during worker execution
}

// Tool is a single callable capability exposed to the LLM.
type Tool interface {
	Definition() llm.ToolDefinition
	Execute(ctx context.Context, tc *TurnContext, rawArgs json.RawMessage) ToolResult
}

// DeferredGroupSummary describes a lazy tool group rendered in the compact system prompt catalog.
type DeferredGroupSummary struct {
	Name      string
	Summary   string
	ToolNames []string
}

type deferredGroup struct {
	name      string
	summary   string
	toolOrder []string
}

// ToolRegistry holds registered tools by name, supporting eager core tools and
// lazily-disclosed deferred groups (Progressive Tool Disclosure).
type ToolRegistry struct {
	mu         sync.RWMutex
	order      []string // eager (always-included) tool names in registration order
	tools      map[string]Tool
	groupOrder []string
	groups     map[string]*deferredGroup
}

// NewToolRegistry creates an empty ToolRegistry.
func NewToolRegistry() *ToolRegistry {
	return &ToolRegistry{
		tools:  make(map[string]Tool),
		groups: make(map[string]*deferredGroup),
	}
}

// Register adds or replaces an eager core tool (always included in every turn).
func (r *ToolRegistry) Register(t Tool) {
	name := t.Definition().Function.Name
	r.mu.Lock()
	defer r.mu.Unlock()
	if _, exists := r.tools[name]; !exists {
		r.order = append(r.order, name)
	}
	r.tools[name] = t
}

// RegisterDeferred adds a tool to a named lazy group. It remains executable at all times,
// but its JSON schema is only attached to LLM requests once its group is activated via
// load_tools or spawn_task(tool_groups=[...]).
func (r *ToolRegistry) RegisterDeferred(group, summary string, t Tool) {
	group = strings.TrimSpace(group)
	if group == "" {
		r.Register(t)
		return
	}
	name := t.Definition().Function.Name
	r.mu.Lock()
	defer r.mu.Unlock()
	g, ok := r.groups[group]
	if !ok {
		g = &deferredGroup{name: group, summary: strings.TrimSpace(summary)}
		r.groups[group] = g
		r.groupOrder = append(r.groupOrder, group)
	} else if g.summary == "" && strings.TrimSpace(summary) != "" {
		g.summary = strings.TrimSpace(summary)
	}
	if _, exists := r.tools[name]; !exists {
		g.toolOrder = append(g.toolOrder, name)
	}
	r.tools[name] = t
}

// DeferredGroups returns summaries of all lazy tool groups in deterministic registration order.
func (r *ToolRegistry) DeferredGroups() []DeferredGroupSummary {
	r.mu.RLock()
	defer r.mu.RUnlock()
	out := make([]DeferredGroupSummary, 0, len(r.groupOrder))
	for _, gn := range r.groupOrder {
		g := r.groups[gn]
		if len(g.toolOrder) == 0 {
			continue
		}
		names := append([]string(nil), g.toolOrder...)
		out = append(out, DeferredGroupSummary{
			Name:      g.name,
			Summary:   g.summary,
			ToolNames: names,
		})
	}
	return out
}

// ResolveGroupNames normalizes requested group names (supporting case-insensitive prefix/alias matches)
// and returns matched canonical group names plus any unknown names.
func (r *ToolRegistry) ResolveGroupNames(requested []string) (matched []string, unknown []string) {
	aliases := map[string]string{
		"arxiv": "arxiv-research",
		"论文":    "arxiv-research",
		"浏览器":   "browser",
		"网页":    "browser",
		"手机":    "phone",
		"小墨":    "hermes",
		"宿主机":   "hermes",
		"图鉴":    "gacha",
		"抽卡":    "gacha",
		"文件":    "workspace",
		"本地文件":  "workspace",
		"工作区":   "workspace",
		"后台命令":  "workspace",
		"文档":    "media",
		"视频":    "media",
		"看视频":   "media",
		"读文档":   "media",
		"世界":    "world",
		"订阅":    "world",
		"黑话":    "world",
		"唤醒":    "world",
		"自唤醒":   "world",
		"备忘":    "world",
		"定时":    "world",
		"周期":    "world",
		"提醒":    "world",
		"新闻":    "world",
		"腾讯新闻":  "world",
		"快讯":    "world",
		"news":  "world",
		"briefing": "world",
	}
	r.mu.RLock()
	defer r.mu.RUnlock()
	seen := make(map[string]bool)
	for _, raw := range requested {
		q := strings.ToLower(strings.TrimSpace(raw))
		if q == "" {
			continue
		}
		if mapped, ok := aliases[q]; ok {
			q = mapped
		}
		found := ""
		for _, gn := range r.groupOrder {
			if strings.ToLower(gn) == q {
				found = gn
				break
			}
		}
		if found == "" {
			for _, gn := range r.groupOrder {
				if strings.HasPrefix(strings.ToLower(gn), q) || strings.Contains(strings.ToLower(gn), q) {
					found = gn
					break
				}
			}
		}
		if found != "" {
			if !seen[found] {
				seen[found] = true
				matched = append(matched, found)
			}
		} else {
			unknown = append(unknown, raw)
		}
	}
	return matched, unknown
}

// GroupToolNames returns the registered tool names belonging to a deferred group.
func (r *ToolRegistry) GroupToolNames(group string) []string {
	r.mu.RLock()
	defer r.mu.RUnlock()
	g, ok := r.groups[group]
	if !ok {
		return nil
	}
	return append([]string(nil), g.toolOrder...)
}

// GroupOf returns the logical group name for a registered tool ("core", a deferred group name, or "mcp"/"unknown").
func (r *ToolRegistry) GroupOf(name string) string {
	name = strings.TrimSpace(name)
	if name == "" {
		return "unknown"
	}
	r.mu.RLock()
	defer r.mu.RUnlock()
	for _, eager := range r.order {
		if eager == name {
			return "core"
		}
	}
	for _, gn := range r.groupOrder {
		for _, tn := range r.groups[gn].toolOrder {
			if tn == name {
				return gn
			}
		}
	}
	if strings.HasPrefix(name, "mcp_") {
		return "mcp"
	}
	return "unknown"
}

// Definitions returns ALL registered tool definitions (eager + deferred) in deterministic order.
func (r *ToolRegistry) Definitions() []llm.ToolDefinition {
	r.mu.RLock()
	defer r.mu.RUnlock()
	defs := make([]llm.ToolDefinition, 0, len(r.tools))
	for _, name := range r.order {
		defs = append(defs, r.tools[name].Definition())
	}
	for _, gn := range r.groupOrder {
		for _, name := range r.groups[gn].toolOrder {
			defs = append(defs, r.tools[name].Definition())
		}
	}
	return defs
}

// DefinitionsFor returns all eager core tools followed by tools belonging to activeGroups.
// Eager tools always appear first in identical order so KV prompt caches stay warm across turns.
func (r *ToolRegistry) DefinitionsFor(activeGroups map[string]bool) []llm.ToolDefinition {
	r.mu.RLock()
	defer r.mu.RUnlock()
	defs := make([]llm.ToolDefinition, 0, len(r.order)+8)
	hasDeferred := len(r.groupOrder) > 0
	for _, name := range r.order {
		if (name == "load_tools" || name == "call_extension") && !hasDeferred {
			continue
		}
		defs = append(defs, r.tools[name].Definition())
	}
	if len(activeGroups) > 0 {
		for _, gn := range r.groupOrder {
			if !activeGroups[gn] {
				continue
			}
			for _, name := range r.groups[gn].toolOrder {
				defs = append(defs, r.tools[name].Definition())
			}
		}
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

// FormatGroupsSpec renders compact, deterministic parameter specifications for the requested
// deferred tool groups so they can be disclosed inside tool outputs or triggering messages and
// invoked via call_extension without ever mutating ChatRequest.Tools (preserving upstream KV cache).
func (r *ToolRegistry) FormatGroupsSpec(groups []string, excluded map[string]bool) string {
	if len(groups) == 0 {
		return ""
	}
	want := make(map[string]bool, len(groups))
	for _, g := range groups {
		want[g] = true
	}
	r.mu.RLock()
	defer r.mu.RUnlock()

	var sb strings.Builder
	for _, gn := range r.groupOrder {
		if !want[gn] {
			continue
		}
		g := r.groups[gn]
		if g == nil || len(g.toolOrder) == 0 {
			continue
		}
		var block strings.Builder
		for _, name := range g.toolOrder {
			if excluded != nil && excluded[name] {
				continue
			}
			t, ok := r.tools[name]
			if !ok {
				continue
			}
			def := t.Definition().Function
			paramsJSON, _ := json.Marshal(def.Parameters)
			block.WriteString(fmt.Sprintf("- `%s`：%s\n  参数 JSON Schema：%s\n", def.Name, strings.TrimSpace(def.Description), string(paramsJSON)))
		}
		if block.Len() > 0 {
			if sb.Len() > 0 {
				sb.WriteString("\n")
			}
			sb.WriteString(fmt.Sprintf("### 工具包 `%s`\n", g.name))
			sb.WriteString(block.String())
		}
	}
	return strings.TrimSpace(sb.String())
}
