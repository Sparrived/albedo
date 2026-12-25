package core

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"sort"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

const foregroundHandoffAge = 120 * time.Second

type foregroundProgress struct{ completed, dispatched bool }

func (p *foregroundProgress) record(call llm.ToolCall, result ToolResult) {
	if result.IsError {
		return
	}
	name, _ := actualHandoffCall(call.Name, call.Arguments)
	switch name {
	case "send_message", "load_tools", "cancel_wake":
		return
	case "spawn_task", "background_exec", "schedule_wake":
		p.dispatched = true
	case "generate_image":
		if strings.Contains(result.Output, "imgjob-") {
			p.dispatched = true
		}
		p.completed = true
	default:
		p.completed = true
	}
}

func retryableHandoffError(err error) bool {
	var e *llm.Error
	return errors.As(err, &e) && e.Retryable && (e.StatusCode == 0 || e.StatusCode >= 500)
}

// An eligible attempt ends the foreground turn even when the bounded pool is
// full. This prevents repeated notices and continued foreground starvation.
func (b *Being) tryAutoHandoff(ctx context.Context, ev Event, tc *TurnContext, messages []llm.Message, progress foregroundProgress) bool {
	if !progress.completed || progress.dispatched || ctx.Err() != nil || b.baseContext().Err() != nil || b.Store == nil || ev.Source != "qq" || ev.Kind != "message" || ev.Actor.IsBot || tc.BotOnlyTurn || !tc.DirectTrigger || (!ev.AddressedToSelf && !strings.HasPrefix(ev.Channel, "qq:private:")) {
		return false
	}
	if !b.AcquireBackgroundSlot() {
		b.Logger.Warn("auto handoff not started: background slots full", "channel", tc.TriggerChannel)
		b.RecordAuditEventDetail(memory.AuditEvent{
			TraceID:       tc.TraceID,
			RootTraceID:   tc.RootTraceID,
			Category:      "turn",
			Action:        "auto_handoff",
			Channel:       tc.TriggerChannel,
			ActorID:       tc.TriggerActorID,
			ActorName:     tc.TriggerActor,
			Status:        "denied",
			Summary:       "auto handoff skipped: background slots full",
		}, map[string]any{"event_id": ev.ID})
		b.handoffReceipt(ctx, tc, "这项任务还没完成，后台暂时满了，这次没有排进去。等空下来，可以把剩下的部分再交给我。")
		return true
	}
	id := fmt.Sprintf("task-%d", time.Now().UnixNano())
	groups := make([]string, 0, len(tc.LoadedGroups))
	for g, enabled := range tc.LoadedGroups {
		if enabled {
			groups = append(groups, g)
		}
	}
	sort.Strings(groups)
	goal := strings.TrimSpace(ev.Content)
	if goal == "" {
		goal = "继续完成当前 QQ 请求"
	}
	b.TrackBackgroundJob(ActiveBackgroundJob{ID: id, Kind: "spawn_task", Channel: tc.TriggerChannel, Summary: goal})
	req := BackgroundTaskRequest{TaskID: id, Goal: truncate(goal, 300), TargetChannel: tc.TriggerChannel, TriggerActor: tc.TriggerActor, TriggerActorID: tc.TriggerActorID, TriggerActors: append([]string(nil), tc.TriggerActors...), TriggerIsMaster: tc.TriggerIsMaster, DirectTrigger: tc.DirectTrigger, ToolGroups: groups, Continuation: append([]llm.Message(nil), messages...), ParentTraceID: tc.TraceID, RootTraceID: tc.RootTraceID}
	b.Logger.Info("foreground work moved to background", "task_id", id, "channel", tc.TriggerChannel)
	b.RecordAuditEventDetail(memory.AuditEvent{
		TraceID:       tc.TraceID,
		RootTraceID:   tc.RootTraceID,
		Category:      "turn",
		Action:        "auto_handoff",
		Channel:       tc.TriggerChannel,
		ActorID:       tc.TriggerActorID,
		ActorName:     tc.TriggerActor,
		Target:        id,
		Status:        "ok",
		Summary:       "foreground work moved to background: " + truncate(goal, 120),
	}, map[string]any{"task_id": id, "groups": groups})
	go b.RunBackgroundTask(req)
	b.handoffReceipt(ctx, tc, fmt.Sprintf("剩下的我转到后台接着做啦（%s），有结果会回到这里。", id))
	return true
}

func (b *Being) handoffReceipt(ctx context.Context, tc *TurnContext, text string) {
	receiptCtx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	args, _ := json.Marshal(map[string]string{"channel": tc.TriggerChannel, "text": text})
	if res := b.Tools.Execute(receiptCtx, tc, "send_message", string(args)); res.IsError {
		b.Logger.Warn("auto handoff receipt not delivered", "channel", tc.TriggerChannel)
	}
}

func actualHandoffCall(name, args string) (string, string) {
	if name == "call_extension" {
		var v struct {
			Tool      string          `json:"tool"`
			Arguments json.RawMessage `json:"arguments"`
		}
		if json.Unmarshal([]byte(args), &v) == nil && strings.TrimSpace(v.Tool) != "" {
			inner := string(v.Arguments)
			if len(inner) > 0 && inner[0] == '"' {
				_ = json.Unmarshal(v.Arguments, &inner)
			}
			return strings.TrimSpace(v.Tool), inner
		}
	}
	return name, args
}

func handoffCallKey(name, args string) string {
	name, args = actualHandoffCall(name, args)
	if strings.TrimSpace(args) == "" {
		args = "{}"
	}
	var obj any
	dec := json.NewDecoder(strings.NewReader(args))
	dec.UseNumber()
	if json.Valid([]byte(args)) && dec.Decode(&obj) == nil {
		if v, err := json.Marshal(obj); err == nil {
			args = string(v)
		}
	}
	return name + "\x00" + args
}

func priorHandoffCalls(messages []llm.Message) map[string]bool {
	prior := make(map[string]bool)
	for _, m := range messages {
		for _, c := range m.ToolCalls {
			prior[handoffCallKey(c.Function.Name, c.Function.Arguments)] = true
		}
	}
	return prior
}

func partialHandoffText(text string) string {
	if strings.TrimSpace(text) == "" {
		return ""
	}
	return "\n已有进度（不代表完成）：" + text
}
