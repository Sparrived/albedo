package tools

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/channel"
	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

type sendBriefingTool struct{}

func (t *sendBriefingTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name: "send_briefing",
			Description: "将结构化快讯/榜单渲染为「Albedo 快讯小卡片 PNG + 附带原文链接的合并转发消息」发出，并将编号、标题与链接完整记入群/私聊历史方便追问。" +
				"支持直接传 command（如 `albedo fetch qqnews -channel tech -limit 12`）、file（快讯 JSON 文件路径），或直接传 title + items。",
			Parameters: schema(map[string]any{
				"channel":       map[string]any{"type": "string", "description": "可选：目标通道 ID（留空则为当前通道）"},
				"command":       map[string]any{"type": "string", "description": "可选：执行并读取其 stdout 的快讯 JSON（例如 `albedo fetch qqnews -channel finance -limit 12`）"},
				"file":          map[string]any{"type": "string", "description": "可选：快讯 JSON 文件路径（$HOME 下相对路径或 /tmp 绝对路径）"},
				"title":         map[string]any{"type": "string", "description": "可选：手填快讯卡片标题（与 items 搭配使用）"},
				"subtitle":      map[string]any{"type": "string", "description": "可选：副标题"},
				"footer":        map[string]any{"type": "string", "description": "可选：卡片底栏提示文案"},
				"items":         map[string]any{"type": "array", "description": "可选：手填快讯条目列表", "items": map[string]any{"type": "object", "properties": map[string]any{"title": map[string]any{"type": "string"}, "url": map[string]any{"type": "string"}, "source": map[string]any{"type": "string"}, "time": map[string]any{"type": "string"}, "summary": map[string]any{"type": "string"}, "badge": map[string]any{"type": "string"}, "is_new": map[string]any{"type": "boolean"}}}},
				"reply_to":      map[string]any{"type": "string", "description": "可选：引用回复的消息 ID"},
				"mentions":      map[string]any{"type": "array", "items": map[string]any{"type": "string"}, "description": "可选：群聊 @ 成员 QQ 号列表"},
				"continue_turn": map[string]any{"type": "boolean", "description": "发完后是否继续思考（默认 false，发完即结束本轮）"},
			}),
		},
	}
}

func (t *sendBriefingTool) Execute(ctx context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Channel      string                 `json:"channel"`
		Command      string                 `json:"command"`
		File         string                 `json:"file"`
		Title        string                 `json:"title"`
		Subtitle     string                 `json:"subtitle"`
		Footer       string                 `json:"footer"`
		Items        []channel.BriefingItem `json:"items"`
		ReplyTo      string                 `json:"reply_to"`
		Mentions     []string               `json:"mentions"`
		ContinueTurn bool                   `json:"continue_turn"`
	}
	if err := json.Unmarshal(raw, &args); err != nil {
		return core.ToolResult{Output: "参数解析失败: " + err.Error(), IsError: true}
	}

	target := strings.TrimSpace(args.Channel)
	if target == "" {
		target = tc.TriggerChannel
	}
	if target == "" || target == "internal" {
		return core.ToolResult{Output: "没有明确的目标 channel，请指定 channel", IsError: true}
	}

	now := time.Now().UTC()
	sameDirect := tc.DirectTrigger && target == tc.TriggerChannel
	if ok, reason := tc.Being.Guard.AllowSend(target, sameDirect, now); !ok {
		tc.Being.RecordAuditEventDetail(memory.AuditEvent{
			TraceID:     tc.TraceID,
			RootTraceID: tc.RootTraceID,
			Category:    "guard",
			Action:      "send_denied",
			Channel:     target,
			ActorID:     tc.TriggerActorID,
			ActorName:   tc.TriggerActor,
			Status:      "denied",
			Summary:     reason,
		}, map[string]any{"direct_trigger": sameDirect, "tool": "send_briefing"})
		return core.ToolResult{Output: "未发送：" + reason, IsError: true}
	}

	var briefing *channel.Briefing
	switch {
	case strings.TrimSpace(args.Command) != "":
		timeoutSec := tc.Being.Config.Guard.BashTimeoutSeconds
		if timeoutSec <= 0 {
			timeoutSec = 60
		}
		runCtx, cancel := context.WithTimeout(ctx, time.Duration(timeoutSec)*time.Second)
		out, exitCode, err := core.RunShellCommand(runCtx, tc.Being.Config.HomeDir, args.Command)
		cancel()
		if err != nil || exitCode != 0 {
			msg := strings.TrimSpace(out)
			if msg == "" && err != nil {
				msg = err.Error()
			}
			return core.ToolResult{Output: fmt.Sprintf("快讯命令执行失败 (exit=%d): %s", exitCode, msg), IsError: true}
		}
		parsed, perr := channel.ParseBriefingJSON(out)
		if perr != nil {
			return core.ToolResult{Output: "快讯命令输出不是合法的 Briefing JSON: " + perr.Error(), IsError: true}
		}
		briefing = parsed

	case strings.TrimSpace(args.File) != "":
		path, err := resolveBriefingJSONPath(tc.Being.Config.HomeDir, args.File)
		if err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		data, err := os.ReadFile(path)
		if err != nil {
			return core.ToolResult{Output: "读取快讯文件失败: " + err.Error(), IsError: true}
		}
		parsed, perr := channel.ParseBriefingJSON(string(data))
		if perr != nil {
			return core.ToolResult{Output: "快讯文件 JSON 解析失败: " + perr.Error(), IsError: true}
		}
		briefing = parsed

	case len(args.Items) > 0:
		norm := (channel.Briefing{
			Title:    args.Title,
			Subtitle: args.Subtitle,
			Footer:   args.Footer,
			Items:    args.Items,
		}).Normalize()
		briefing = &norm

	default:
		return core.ToolResult{Output: "请提供 command、file 或 items 之一", IsError: true}
	}

	if strings.TrimSpace(args.Title) != "" {
		briefing.Title = strings.TrimSpace(args.Title)
	}
	if strings.TrimSpace(args.Subtitle) != "" {
		briefing.Subtitle = strings.TrimSpace(args.Subtitle)
	}
	if strings.TrimSpace(args.Footer) != "" {
		briefing.Footer = strings.TrimSpace(args.Footer)
	}
	norm := briefing.Normalize()
	if len(norm.Items) == 0 {
		return core.ToolResult{Output: "快讯条目为空，未发送", IsError: true}
	}

	msgID, err := tc.Being.DeliverBriefing(ctx, target, &norm, args.ReplyTo, args.Mentions, "")
	if err != nil {
		return core.ToolResult{Output: "快讯发送失败（未确认送达，不要声称已发）: " + err.Error(), IsError: true}
	}

	tc.SentCount++
	if strings.Contains(target, ":group:") {
		if !sameDirect {
			tc.Being.Guard.RecordProactiveGroupSend(target, now)
		}
		tc.Being.Guard.MarkSpoke(
			target,
			tc.BotOnlyTurn && target == tc.TriggerChannel,
			tc.AddressedTurn && target == tc.TriggerChannel,
			tc.PartnerTurn && target == tc.TriggerChannel,
			tc.TriggerActors,
			now,
		)
	} else if strings.Contains(target, ":private:") && tc.BotOnlyTurn && target == tc.TriggerChannel {
		tc.Being.Guard.MarkSpoke(target, true, true, true, nil, now)
	}

	endTurn := !args.ContinueTurn
	var out strings.Builder
	fmt.Fprintf(&out, "已发送快讯卡片与带链接合并转发到 %s（%s，共 %d 条", target, norm.Title, len(norm.Items))
	if msgID != "" {
		fmt.Fprintf(&out, "，msg_id=%s", msgID)
	}
	out.WriteString("）。\n")
	for i, it := range norm.Items {
		fmt.Fprintf(&out, "%02d. %s\n", i+1, it.Title)
	}
	return core.ToolResult{Output: strings.TrimSpace(out.String()), EndTurn: endTurn}
}

func resolveBriefingJSONPath(homeDir, raw string) (string, error) {
	p := strings.TrimSpace(raw)
	if strings.HasPrefix(p, "/tmp/") {
		return p, nil
	}
	return resolveHomePath(homeDir, p)
}
