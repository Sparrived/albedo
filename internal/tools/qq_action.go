package tools

import (
	"context"
	"encoding/json"
	"strings"

	"github.com/Sparrived/albedo/internal/channel"
	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
)

// ---------------------------------------------------------------------------
// qq_action (decoupled native QQ / NapCat queries & actions via ActionExecutor)
// ---------------------------------------------------------------------------

type qqActionTool struct{}

func (t *qqActionTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "qq_action",
			Description: "执行 QQ 原生查询与常用操作：查群成员列表、查群名片/用户信息、浏览/下载群文件到 ~/group_files/、读取合并转发消息、拉取群近期历史记录、给好友点赞。",
			Parameters: schema(map[string]any{
				"action": map[string]any{
					"type":        "string",
					"enum":        []string{"group_members", "user_info", "group_files", "download_group_file", "read_forward", "send_like", "group_history"},
					"description": "操作类型：group_members / user_info / group_files / download_group_file / read_forward / send_like / group_history",
				},
				"group_id":   map[string]any{"type": "string", "description": "群号（在群聊中留空会自动取当前群号）"},
				"user_id":    map[string]any{"type": "string", "description": "目标 QQ 号（user_info / send_like 需要）"},
				"query":      map[string]any{"type": "string", "description": "可选：group_members 时的昵称/QQ号筛选关键词"},
				"folder_id":  map[string]any{"type": "string", "description": "可选：group_files 时的子文件夹 ID"},
				"file_id":    map[string]any{"type": "string", "description": "download_group_file 时的文件 ID"},
				"busid":      map[string]any{"type": "string", "description": "可选：download_group_file 时的 busid"},
				"file_name":  map[string]any{"type": "string", "description": "可选：download_group_file 保存的文件名"},
				"forward_id": map[string]any{"type": "string", "description": "read_forward 时的合并转发 ID"},
				"times":      map[string]any{"type": "integer", "description": "send_like 点赞次数（1~10）"},
				"count":      map[string]any{"type": "integer", "description": "group_history 拉取条数（默认 20，最大 40）"},
			}, "action"),
		},
	}
}

func (t *qqActionTool) Execute(ctx context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var params map[string]any
	if err := json.Unmarshal(raw, &params); err != nil {
		return core.ToolResult{Output: "参数解析失败: " + err.Error(), IsError: true}
	}
	action, _ := params["action"].(string)
	if strings.TrimSpace(action) == "" {
		return core.ToolResult{Output: "action 不能为空", IsError: true}
	}
	// Auto-fill group_id from trigger channel when omitted inside a group conversation.
	if gid, _ := params["group_id"].(string); strings.TrimSpace(gid) == "" && strings.HasPrefix(tc.TriggerChannel, "qq:group:") {
		params["group_id"] = strings.TrimPrefix(tc.TriggerChannel, "qq:group:")
	}

	ch, ok := tc.Being.ChannelFor("qq")
	if !ok {
		return core.ToolResult{Output: "当前未连接 QQ 通道", IsError: true}
	}
	exec, ok := ch.(channel.ActionExecutor)
	if !ok {
		return core.ToolResult{Output: "当前通道不支持原生操作", IsError: true}
	}
	out, err := exec.ExecuteAction(ctx, action, params)
	if err != nil {
		return core.ToolResult{Output: "QQ 操作失败: " + err.Error(), IsError: true}
	}
	return core.ToolResult{Output: out}
}
