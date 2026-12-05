package tools

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/meme"
)

type manageMemeTool struct{}

func (t *manageMemeTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "manage_meme",
			Description: "查看、教导或纠偏群聊/私聊黑话与梗词典（支持 list / stats / teach / disable / enable / pin）。写入类操作仅限主人临雀触发。",
			Parameters: schema(map[string]any{
				"action": map[string]any{
					"type":        "string",
					"enum":        []string{"list", "stats", "teach", "teach_jargon", "disable", "enable", "pin"},
					"description": "操作类型：list 查看词条，stats 看统计，teach 教新梗，disable/enable/pin 调整状态",
				},
				"id": map[string]any{
					"type":        "integer",
					"description": "enable/pin 或精确 disable 时指定的词条 ID",
				},
				"query": map[string]any{
					"type":        "string",
					"description": "list 筛选或 disable 按关键词批量禁用",
				},
				"status": map[string]any{
					"type":        "string",
					"description": "list 时按状态过滤（active/settled/pinned/candidate/rejected/disabled）",
				},
				"term": map[string]any{
					"type":        "string",
					"description": "teach 时的梗/黑话词条",
				},
				"meaning": map[string]any{
					"type":        "string",
					"description": "teach 时的释义",
				},
				"vibe": map[string]any{
					"type":        "string",
					"description": "teach 时的使用语境/调侃方式（可选）",
				},
				"match_mode": map[string]any{
					"type":        "string",
					"enum":        []string{"auto", "exact_punct"},
					"description": "teach 匹配模式（单字梗建议 exact_punct，默认 auto）",
				},
			}, "action"),
		},
	}
}

func (t *manageMemeTool) Execute(_ context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	if tc == nil || tc.Being == nil || tc.Being.Meme == nil || tc.Being.Meme.Store() == nil {
		return core.ToolResult{Output: "黑话词典模块当前未启用。", IsError: true}
	}
	var args struct {
		Action    string `json:"action"`
		ID        int64  `json:"id"`
		Query     string `json:"query"`
		Status    string `json:"status"`
		Term      string `json:"term"`
		Meaning   string `json:"meaning"`
		Vibe      string `json:"vibe"`
		MatchMode string `json:"match_mode"`
	}
	if err := json.Unmarshal(raw, &args); err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}

	st := tc.Being.Meme.Store()
	action := strings.TrimSpace(args.Action)
	now := time.Now().UTC()

	switch action {
	case "stats":
		s, err := st.Stats()
		if err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		return core.ToolResult{Output: fmt.Sprintf(
			"黑话/梗词典：总 %d（生效 %d / 置顶 %d / 候选中 %d / 排除 %d / 禁用 %d）",
			s.JargonTotal, s.JargonActive, s.JargonPinned, s.JargonCandidate, s.JargonRejected, s.JargonDisabled,
		)}

	case "list":
		jargons, err := st.ListJargons(args.Status, args.Query, 30)
		if err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		if len(jargons) == 0 {
			return core.ToolResult{Output: "没有匹配的梗词条目。"}
		}
		var out strings.Builder
		out.WriteString(fmt.Sprintf("【黑话/梗词典 (%d 条)】\n", len(jargons)))
		for _, j := range jargons {
			vibe := ""
			if j.Vibe != "" {
				vibe = " | 语境: " + j.Vibe
			}
			out.WriteString(fmt.Sprintf("- #%d [%s | x%d] %s：%s%s\n", j.ID, j.Status, j.SeenCount, j.Term, j.Meaning, vibe))
		}
		return core.ToolResult{Output: strings.TrimSpace(out.String())}

	case "teach", "teach_jargon", "disable", "enable", "pin":
		if !tc.TriggerIsMaster {
			return core.ToolResult{Output: "只有主人临雀可以修改、教导或禁用梗词条目。", IsError: true}
		}
	default:
		return core.ToolResult{Output: "不支持的 action: " + action, IsError: true}
	}

	switch action {
	case "teach", "teach_jargon":
		j, err := st.PinJargon(args.Term, args.Meaning, args.Vibe, args.MatchMode, now)
		if err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		return core.ToolResult{Output: fmt.Sprintf("已记住并置顶梗词 #%d「%s」：%s", j.ID, j.Term, j.Meaning)}

	case "disable":
		if args.ID > 0 {
			ok, err := st.SetJargonStatus(args.ID, meme.JargonDisabled)
			if err != nil {
				return core.ToolResult{Output: err.Error(), IsError: true}
			}
			if !ok {
				return core.ToolResult{Output: fmt.Sprintf("未找到黑话 #%d", args.ID), IsError: true}
			}
			return core.ToolResult{Output: fmt.Sprintf("已禁用黑话 #%d", args.ID)}
		}
		n, err := st.DisableByQuery(args.Query)
		if err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		return core.ToolResult{Output: fmt.Sprintf("已按「%s」禁用 %d 条黑话。", args.Query, n)}

	case "enable", "pin":
		if args.ID <= 0 {
			return core.ToolResult{Output: "请提供 id", IsError: true}
		}
		target := meme.JargonActive
		if action == "pin" {
			target = meme.JargonPinned
		}
		ok, err := st.SetJargonStatus(args.ID, target)
		if err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		if !ok {
			return core.ToolResult{Output: fmt.Sprintf("未找到黑话 #%d", args.ID), IsError: true}
		}
		return core.ToolResult{Output: fmt.Sprintf("已将黑话 #%d 设为 %s", args.ID, target)}
	}
	return core.ToolResult{Output: "ok"}
}
