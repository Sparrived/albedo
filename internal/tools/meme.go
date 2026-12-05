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
			Description: "查看、教导或纠偏群聊/私聊梗词典与接梗表达习惯库（支持 list / stats / teach_jargon / teach_expression / disable / enable / pin）。写入类操作仅限主人临雀触发。",
			Parameters: schema(map[string]any{
				"action": map[string]any{
					"type":        "string",
					"enum":        []string{"list", "stats", "teach_jargon", "teach_expression", "disable", "enable", "pin"},
					"description": "操作类型：list 查看条目，stats 看统计，teach_jargon 教黑话，teach_expression 教接梗方式，disable/enable/pin 调整状态",
				},
				"kind": map[string]any{
					"type":        "string",
					"enum":        []string{"jargon", "expression", "all"},
					"description": "list/disable/enable/pin 时指定的库类型（默认 all；enable/pin 时填 jargon 或 expression）",
				},
				"id": map[string]any{
					"type":        "integer",
					"description": "enable/pin 或精确 disable 时可指定的条目 ID",
				},
				"query": map[string]any{
					"type":        "string",
					"description": "list 筛选或 disable 按关键词批量禁用（例如禁用某个口癖）",
				},
				"status": map[string]any{
					"type":        "string",
					"description": "list 时按状态过滤（active/pinned/candidate/rejected/disabled）",
				},
				"term": map[string]any{
					"type":        "string",
					"description": "teach_jargon 时的梗/黑话词条",
				},
				"meaning": map[string]any{
					"type":        "string",
					"description": "teach_jargon 时的释义",
				},
				"vibe": map[string]any{
					"type":        "string",
					"description": "teach_jargon 时的使用语境/调侃方式（可选）",
				},
				"match_mode": map[string]any{
					"type":        "string",
					"enum":        []string{"auto", "exact_punct"},
					"description": "teach_jargon 匹配模式（单字梗建议 exact_punct，默认 auto）",
				},
				"situation": map[string]any{
					"type":        "string",
					"description": "teach_expression 时的适用情境",
				},
				"triggers": map[string]any{
					"type":        "array",
					"items":       map[string]any{"type": "string"},
					"description": "teach_expression 时的触发关键词列表",
				},
				"style": map[string]any{
					"type":        "string",
					"description": "teach_expression 时的自然接梗/表达方式",
				},
				"expr_kind": map[string]any{
					"type":        "string",
					"enum":        []string{"riff", "phrasing"},
					"description": "teach_expression 类型（riff 接梗 / phrasing 语态，默认 riff）",
				},
			}, "action"),
		},
	}
}

func (t *manageMemeTool) Execute(_ context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	if tc == nil || tc.Being == nil || tc.Being.Meme == nil || tc.Being.Meme.Store() == nil {
		return core.ToolResult{Output: "梗学习与表达模块当前未启用。", IsError: true}
	}
	var args struct {
		Action    string   `json:"action"`
		Kind      string   `json:"kind"`
		ID        int64    `json:"id"`
		Query     string   `json:"query"`
		Status    string   `json:"status"`
		Term      string   `json:"term"`
		Meaning   string   `json:"meaning"`
		Vibe      string   `json:"vibe"`
		MatchMode string   `json:"match_mode"`
		Situation string   `json:"situation"`
		Triggers  []string `json:"triggers"`
		Style     string   `json:"style"`
		ExprKind  string   `json:"expr_kind"`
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
			"梗词典：总 %d（生效 %d / 置顶 %d / 候选中 %d / 排除 %d / 禁用 %d）\n接梗表达库：总 %d（生效 %d / 置顶 %d / 禁用 %d）",
			s.JargonTotal, s.JargonActive, s.JargonPinned, s.JargonCandidate, s.JargonRejected, s.JargonDisabled,
			s.ExprTotal, s.ExprActive, s.ExprPinned, s.ExprDisabled,
		)}

	case "list":
		kind := strings.TrimSpace(args.Kind)
		if kind == "" {
			kind = "all"
		}
		var out strings.Builder
		if kind == "all" || kind == "jargon" {
			jargons, err := st.ListJargons(args.Status, args.Query, 20)
			if err != nil {
				return core.ToolResult{Output: err.Error(), IsError: true}
			}
			out.WriteString(fmt.Sprintf("【黑话/梗词典 (%d 条)】\n", len(jargons)))
			for _, j := range jargons {
				vibe := ""
				if j.Vibe != "" {
					vibe = " | 语境: " + j.Vibe
				}
				out.WriteString(fmt.Sprintf("- #%d [%s | x%d] %s：%s%s\n", j.ID, j.Status, j.SeenCount, j.Term, j.Meaning, vibe))
			}
		}
		if kind == "all" || kind == "expression" {
			exprs, err := st.ListExpressions(args.Status, args.Query, 20)
			if err != nil {
				return core.ToolResult{Output: err.Error(), IsError: true}
			}
			if out.Len() > 0 {
				out.WriteByte('\n')
			}
			out.WriteString(fmt.Sprintf("【接梗与表达库 (%d 条)】\n", len(exprs)))
			for _, e := range exprs {
				out.WriteString(fmt.Sprintf("- #%d [%s/%s | x%d] 当「%s」(触发:%s) → 「%s」\n",
					e.ID, e.Status, e.Kind, e.SeenCount, e.Situation, strings.Join(e.Triggers, "/"), e.Style))
			}
		}
		if out.Len() == 0 {
			return core.ToolResult{Output: "没有匹配的梗或表达条目。"}
		}
		return core.ToolResult{Output: strings.TrimSpace(out.String())}

	case "teach_jargon", "teach_expression", "disable", "enable", "pin":
		if !tc.TriggerIsMaster {
			return core.ToolResult{Output: "只有主人临雀可以修改、教导或禁用梗库条目。", IsError: true}
		}
	default:
		return core.ToolResult{Output: "不支持的 action: " + action, IsError: true}
	}

	switch action {
	case "teach_jargon":
		j, err := st.PinJargon(args.Term, args.Meaning, args.Vibe, args.MatchMode, now)
		if err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		return core.ToolResult{Output: fmt.Sprintf("已记住并置顶梗词 #%d「%s」：%s", j.ID, j.Term, j.Meaning)}

	case "teach_expression":
		ex, created, err := st.UpsertExpression(args.ExprKind, args.Situation, args.Triggers, args.Style, meme.ExprPinned, "master", 0, now)
		if err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		verb := "已合并并置顶"
		if created {
			verb = "已新增并置顶"
		}
		return core.ToolResult{Output: fmt.Sprintf("%s接梗表达 #%d：当「%s」→「%s」", verb, ex.ID, ex.Situation, ex.Style)}

	case "disable":
		if args.ID > 0 {
			kind := strings.TrimSpace(args.Kind)
			if kind == "expression" {
				ok, err := st.SetExpressionStatus(args.ID, meme.ExprDisabled)
				if err != nil {
					return core.ToolResult{Output: err.Error(), IsError: true}
				}
				if !ok {
					return core.ToolResult{Output: fmt.Sprintf("未找到表达 #%d", args.ID), IsError: true}
				}
				return core.ToolResult{Output: fmt.Sprintf("已禁用表达 #%d", args.ID)}
			}
			ok, err := st.SetJargonStatus(args.ID, meme.JargonDisabled)
			if err != nil {
				return core.ToolResult{Output: err.Error(), IsError: true}
			}
			if !ok {
				return core.ToolResult{Output: fmt.Sprintf("未找到黑话 #%d", args.ID), IsError: true}
			}
			return core.ToolResult{Output: fmt.Sprintf("已禁用黑话 #%d", args.ID)}
		}
		n1, n2, err := st.DisableByQuery(args.Query)
		if err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		return core.ToolResult{Output: fmt.Sprintf("已按「%s」禁用 %d 条黑话、%d 条表达。", args.Query, n1, n2)}

	case "enable", "pin":
		if args.ID <= 0 {
			return core.ToolResult{Output: "请提供 id", IsError: true}
		}
		kind := strings.TrimSpace(args.Kind)
		if kind == "expression" {
			target := meme.ExprActive
			if action == "pin" {
				target = meme.ExprPinned
			}
			ok, err := st.SetExpressionStatus(args.ID, target)
			if err != nil {
				return core.ToolResult{Output: err.Error(), IsError: true}
			}
			if !ok {
				return core.ToolResult{Output: fmt.Sprintf("未找到表达 #%d", args.ID), IsError: true}
			}
			return core.ToolResult{Output: fmt.Sprintf("已将表达 #%d 设为 %s", args.ID, target)}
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
