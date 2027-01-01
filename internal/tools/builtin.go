package tools

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/channel"
	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

// RegisterBuiltin installs core Albedo affordances onto a Being.
// High-frequency conversational/research/vision tools stay eager; rarely used
// file/media/world/schedule tools are placed in deferred groups disclosed via
// load_tools and invoked via call_extension so ChatRequest.Tools stays compact
// and 100% immutable across turns (preserving upstream KV prompt caches).
func RegisterBuiltin(b *core.Being) {
	b.Tools.Register(&sendMessageTool{})
	b.Tools.Register(&loadToolsTool{})
	b.Tools.Register(&callExtensionTool{})
	b.Tools.Register(&bashTool{})
	b.Tools.Register(&spawnTaskTool{})
	b.Tools.Register(&memoryReadTool{})
	b.Tools.Register(&memoryWriteTool{})
	b.Tools.Register(&searchHistoryTool{})
	b.Tools.Register(&webFetchTool{})
	b.Tools.Register(&webSearchTool{})
	b.Tools.Register(&readImageTool{})
	b.Tools.Register(&generateImageTool{})
	b.Tools.Register(&managePortraitsTool{})
	b.Tools.Register(&qqActionTool{})
	b.Tools.Register(&scheduleWakeTool{})
	b.Tools.Register(&cancelWakeTool{})

	const workspaceSummary = "读写家目录文件与提交后台长命令（file_read/file_write/file_list/background_exec）"
	b.Tools.RegisterDeferred("workspace", workspaceSummary, &fileReadTool{})
	b.Tools.RegisterDeferred("workspace", workspaceSummary, &fileWriteTool{})
	b.Tools.RegisterDeferred("workspace", workspaceSummary, &fileListTool{})
	b.Tools.RegisterDeferred("workspace", workspaceSummary, &backgroundExecTool{})

	const mediaSummary = "阅读长文档（PDF/Office/纯文本）与快看视频/听原声（read_document/watch_video）"
	b.Tools.RegisterDeferred("media", mediaSummary, &readDocumentTool{})
	b.Tools.RegisterDeferred("media", mediaSummary, &watchVideoTool{})

	const worldSummary = "维护群黑话词典与发送结构化快讯小卡片（manage_meme/send_briefing）"
	b.Tools.RegisterDeferred("world", worldSummary, &manageMemeTool{})
	b.Tools.RegisterDeferred("world", worldSummary, &sendBriefingTool{})
}

func schema(props map[string]any, required ...string) map[string]any {
	s := map[string]any{
		"type":       "object",
		"properties": props,
	}
	if len(required) > 0 {
		s["required"] = required
	}
	return s
}

func resolveHomePath(homeDir, raw string) (string, error) {
	p := strings.TrimSpace(raw)
	if p == "" {
		return homeDir, nil
	}
	if p == "~" {
		p = homeDir
	} else if strings.HasPrefix(p, "~/") || strings.HasPrefix(p, `~\`) {
		p = filepath.Join(homeDir, p[2:])
	} else if !filepath.IsAbs(p) {
		p = filepath.Join(homeDir, p)
	}
	absHome, _ := filepath.Abs(homeDir)
	absTarget, err := filepath.Abs(p)
	if err != nil {
		return "", err
	}
	if absTarget != absHome && !strings.HasPrefix(absTarget, absHome+string(filepath.Separator)) {
		return "", fmt.Errorf("path %q must stay inside your $HOME (%s)", raw, homeDir)
	}
	return absTarget, nil
}

// ---------------------------------------------------------------------------
// 1. send_message
// ---------------------------------------------------------------------------

type sendMessageTool struct{}

func (t *sendMessageTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "send_message",
			Description: "向指定通道发送消息（支持文字、本地图片、本地文件、表情包、引用回复、@某人、戳一戳）。不传 channel 时默认发回触发本轮的通道。",
			Parameters: schema(map[string]any{
				"channel":       map[string]any{"type": "string", "description": "目标通道 ID，如 qq:private:123456 或 qq:group:987654；留空则发回当前通道"},
				"text":          map[string]any{"type": "string", "description": "要发出去的正文（可为空）。日常闲聊用简短自然口语、不带 Markdown 符号；认真答疑、写攻略、总结对比或贴代码时，可直接使用标准 Markdown（标题、列表、表格、代码块），系统会自动渲染为卡片并附可复制原文"},
				"images":        map[string]any{"type": "array", "items": map[string]any{"type": "string"}, "description": "要发送的本地图片路径列表（支持 ~/ 开头）"},
				"files":         map[string]any{"type": "array", "items": map[string]any{"type": "string"}, "description": "要发送的本地文件路径列表（支持 ~/ 开头）"},
				"stickers":      map[string]any{"type": "array", "items": map[string]any{"type": "string"}, "description": "可选：情绪到位、想皮一下时偶尔附带的表情包名；平时正常文字聊天留空即可"},
				"reply_to":      map[string]any{"type": "string", "description": "可选：引用的原消息 msg_id"},
				"mentions":      map[string]any{"type": "array", "items": map[string]any{"type": "string"}, "description": "可选：在群聊里 @ 的用户 ID 列表"},
				"poke_user":     map[string]any{"type": "string", "description": "可选：戳一戳某个用户 ID"},
				"continue_turn": map[string]any{"type": "boolean", "description": "发完这条消息后是否还要继续在本轮调用其他工具（默认 false，发完即结束本轮）"},
			}),
		},
	}
}

func (t *sendMessageTool) Execute(ctx context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Channel      string   `json:"channel"`
		Text         string   `json:"text"`
		Images       []string `json:"images"`
		Files        []string `json:"files"`
		Stickers     []string `json:"stickers"`
		ReplyTo      string   `json:"reply_to"`
		Mentions     []string `json:"mentions"`
		PokeUser     string   `json:"poke_user"`
		ContinueTurn bool     `json:"continue_turn"`
	}
	if err := json.Unmarshal(raw, &args); err != nil {
		return core.ToolResult{Output: "参数解析失败: " + err.Error(), IsError: true}
	}
	target := strings.TrimSpace(args.Channel)
	if target == "" {
		target = tc.TriggerChannel
	}
	if target == "" || target == "internal" {
		return core.ToolResult{Output: "没有明确的目标 channel，请指定 channel（如主人私聊通道）", IsError: true}
	}

	now := time.Now().UTC()
	sameDirect := tc.DirectTrigger && target == tc.TriggerChannel
	scheduledBypass := tc.ScheduledWake && !sameDirect
	var ok bool
	var reason string
	if scheduledBypass {
		ok, reason = tc.Being.Guard.AllowScheduledSend(target, now)
	} else {
		ok, reason = tc.Being.Guard.AllowSend(target, sameDirect, now)
	}
	if !ok {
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
		}, map[string]any{"direct_trigger": sameDirect, "scheduled_wake": tc.ScheduledWake})
		return core.ToolResult{Output: "未发送：" + reason, IsError: true}
	}

	ch, ok := tc.Being.ChannelFor(target)
	if !ok {
		return core.ToolResult{Output: fmt.Sprintf("未找到通道适配器: %s", target), IsError: true}
	}

	var resolvedImages, resolvedFiles, resolvedStickers []string
	for _, p := range args.Images {
		rp, err := resolveReadableMediaPath(tc.Being, p)
		if err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		resolvedImages = append(resolvedImages, rp)
	}
	for _, p := range args.Files {
		rp, err := resolveHomePath(tc.Being.Config.HomeDir, p)
		if err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		if _, err := os.Stat(rp); err != nil {
			return core.ToolResult{Output: fmt.Sprintf("文件不存在: %s", p), IsError: true}
		}
		resolvedFiles = append(resolvedFiles, rp)
	}
	if len(args.Stickers) > 0 {
		for _, name := range args.Stickers {
			if sp, found := tc.Being.Workspace.PickSticker(name); found {
				resolvedStickers = append(resolvedStickers, sp)
			}
		}
	}

	if strings.TrimSpace(args.Text) == "" && len(resolvedImages) == 0 && len(resolvedFiles) == 0 && len(resolvedStickers) == 0 && strings.TrimSpace(args.PokeUser) == "" {
		return core.ToolResult{Output: "消息内容为空，未发送", IsError: true}
	}

	msgID, err := ch.Send(ctx, channel.OutgoingMessage{
		Channel:      target,
		Text:         strings.TrimSpace(args.Text),
		ImagePaths:   resolvedImages,
		FilePaths:    resolvedFiles,
		StickerPaths: resolvedStickers,
		ReplyToID:    strings.TrimSpace(args.ReplyTo),
		MentionIDs:   args.Mentions,
		PokeUserID:   strings.TrimSpace(args.PokeUser),
	})
	if err != nil {
		return core.ToolResult{Output: "发送失败（未确认送达，不要声称已发）: " + err.Error(), IsError: true}
	}

	tc.SentCount++
	if strings.Contains(target, ":group:") {
		if scheduledBypass {
			tc.Being.Guard.RecordScheduledGroupSend(target, now)
		} else if !sameDirect {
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

	// Record outgoing message in history (preserving image/file paths in MediaJSON so follow-up edits find them immediately).
	summary := strings.TrimSpace(args.Text)
	var sentMedia []core.MediaAttachment
	for _, p := range resolvedImages {
		sentMedia = append(sentMedia, core.MediaAttachment{Kind: "image", Path: p})
	}
	for _, p := range resolvedFiles {
		sentMedia = append(sentMedia, core.MediaAttachment{Kind: "file", Path: p, Name: filepath.Base(p)})
	}
	if len(resolvedImages) > 0 && summary == "" {
		summary = fmt.Sprintf("[发了 %d 张图]", len(resolvedImages))
	}
	if len(resolvedFiles) > 0 && summary == "" {
		summary = fmt.Sprintf("[发了 %d 个文件]", len(resolvedFiles))
	}
	// Only note stickers in transcript when sent without text, avoiding self-reinforcing sticker-every-turn bias.
	if summary == "" && len(args.Stickers) > 0 {
		summary = fmt.Sprintf("[表情包: %s]", strings.Join(args.Stickers, ","))
	}
	if args.PokeUser != "" {
		summary += fmt.Sprintf(" [戳了 %s]", args.PokeUser)
	}
	if err := tc.Being.Store.AppendEvent(memory.HistoryEntry{
		ID:        fmt.Sprintf("out-%d", time.Now().UnixNano()),
		Source:    ch.Name(),
		Channel:   target,
		Role:      "assistant",
		ActorID:   "self",
		ActorName: tc.Being.Config.Name,
		Kind:      "message",
		Content:   strings.TrimSpace(summary),
		MediaJSON: memory.EncodeMedia(sentMedia),
		Timestamp: now,
	}); err != nil {
		tc.Being.Logger.Warn("persist outgoing event failed", "channel", target, "err", err)
	}

	endTurn := !args.ContinueTurn
	if msgID != "" {
		return core.ToolResult{Output: fmt.Sprintf("已发送到 %s (msg_id=%s)", target, msgID), EndTurn: endTurn}
	}
	return core.ToolResult{Output: fmt.Sprintf("已发送到 %s", target), EndTurn: endTurn}
}

// ---------------------------------------------------------------------------
// 2. bash & background_exec
// ---------------------------------------------------------------------------

type bashTool struct{}

func (t *bashTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "bash",
			Description: "在你的家目录（$HOME）下执行一条短耗时 shell 命令（用于跑 Python、图像处理、文件解析、自动化脚本等）。Python 已默认直连预装 venv（含 Pillow、requests、bs4、lxml、numpy、scipy、cv2、matplotlib、python-pptx、pypdf、openpyxl、cairosvg 等），系统已装 curl、wget、ffmpeg、ImageMagick（convert/montage/identify）、jq、rg、git、gh，可直接调用无需探测环境。耗时较长的任务请改用 background_exec。",
			Parameters: schema(map[string]any{
				"command":         map[string]any{"type": "string", "description": "要执行的命令"},
				"timeout_seconds": map[string]any{"type": "integer", "description": "可选超时秒数（默认 60，最大 180）"},
			}, "command"),
		},
	}
}

func (t *bashTool) Execute(ctx context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Command        string `json:"command"`
		TimeoutSeconds int    `json:"timeout_seconds"`
	}
	if err := json.Unmarshal(raw, &args); err != nil || strings.TrimSpace(args.Command) == "" {
		return core.ToolResult{Output: "command 不能为空", IsError: true}
	}
	timeout := tc.Being.Config.Guard.BashTimeoutSeconds
	if args.TimeoutSeconds > 0 {
		timeout = args.TimeoutSeconds
	}
	if timeout > 180 {
		timeout = 180
	}
	runCtx, cancel := context.WithTimeout(ctx, time.Duration(timeout)*time.Second)
	defer cancel()

	out, exitCode, err := runShellCommand(runCtx, tc.Being.Config.HomeDir, args.Command)
	if truncated, ok := core.TruncateUTF8Head(out, 12000); ok {
		out = truncated + "\n...(输出过长已截断)"
	} else {
		out = truncated
	}
	if err != nil {
		return core.ToolResult{
			Output:  fmt.Sprintf("exit_code=%d (%v)\n%s", exitCode, err, out),
			IsError: true,
		}
	}
	if strings.TrimSpace(out) == "" {
		out = "(无输出)"
	}
	return core.ToolResult{Output: fmt.Sprintf("exit_code=%d\n%s", exitCode, out)}
}

type backgroundExecTool struct{}

func (t *backgroundExecTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "background_exec",
			Description: "在后台异步运行耗时较长的命令（构建、训练、大下载、长时间脚本等）。命令结束后会自动产生事件叫醒你并带回输出。",
			Parameters: schema(map[string]any{
				"command":         map[string]any{"type": "string", "description": "要在后台执行的命令"},
				"timeout_seconds": map[string]any{"type": "integer", "description": "可选超时秒数（默认 600，最大 3600）"},
			}, "command"),
		},
	}
}

func (t *backgroundExecTool) Execute(_ context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Command        string `json:"command"`
		TimeoutSeconds int    `json:"timeout_seconds"`
	}
	if err := json.Unmarshal(raw, &args); err != nil || strings.TrimSpace(args.Command) == "" {
		return core.ToolResult{Output: "command 不能为空", IsError: true}
	}
	if !tc.Being.AcquireBackgroundSlot() {
		return core.ToolResult{Output: "后台并发任务已满，请等现有任务完成", IsError: true}
	}
	timeout := 600
	if args.TimeoutSeconds > 0 {
		timeout = args.TimeoutSeconds
	}
	if timeout > 3600 {
		timeout = 3600
	}

	jobID := fmt.Sprintf("job-%d", time.Now().UnixNano())
	started := time.Now().UTC()
	channelID := tc.TriggerChannel
	if channelID == "" {
		channelID = "internal"
	}
	parentTraceID := tc.TraceID
	rootTraceID := tc.RootTraceID
	if rootTraceID == "" {
		rootTraceID = parentTraceID
	}
	if rootTraceID == "" {
		rootTraceID = jobID
	}
	_ = tc.Being.Store.SaveJob(memory.BackgroundJob{
		ID:        jobID,
		Command:   args.Command,
		Channel:   channelID,
		Status:    "running",
		StartedAt: started,
	})
	tc.Being.RecordAuditEventDetail(memory.AuditEvent{
		TraceID:       jobID,
		ParentTraceID: parentTraceID,
		RootTraceID:   rootTraceID,
		Category:      "job",
		Action:        "background_exec_start",
		Channel:       channelID,
		ActorID:       tc.TriggerActorID,
		ActorName:     tc.TriggerActor,
		Target:        jobID,
		Status:        "ok",
		Summary:       memory.SanitizeAuditText(args.Command, 240),
		Timestamp:     started,
	}, map[string]any{"timeout_seconds": timeout})

	being := tc.Being
	homeDir := being.Config.HomeDir
	cmdStr := args.Command
	directTrigger := tc.DirectTrigger
	triggerActors := append([]string(nil), tc.TriggerActors...)
	triggerActor := tc.TriggerActor
	triggerActorID := tc.TriggerActorID
	being.TrackBackgroundJob(core.ActiveBackgroundJob{
		ID:        jobID,
		Kind:      "background_exec",
		Channel:   channelID,
		Summary:   cmdStr,
		StartedAt: started,
	})

	go func() {
		defer being.ReleaseBackgroundSlot()
		defer being.FinishBackgroundJob(jobID)
		runCtx, cancel := context.WithTimeout(context.Background(), time.Duration(timeout)*time.Second)
		defer cancel()
		out, exitCode, err := runShellCommand(runCtx, homeDir, cmdStr)
		out, _ = core.TruncateUTF8Tail(out, 8000)
		status := "done"
		auditStatus := "ok"
		if err != nil {
			status = "failed"
			auditStatus = "error"
		}
		endedAt := time.Now().UTC()
		_ = being.Store.SaveJob(memory.BackgroundJob{
			ID:        jobID,
			Command:   cmdStr,
			Channel:   channelID,
			Status:    status,
			Output:    out,
			StartedAt: started,
			EndedAt:   endedAt,
		})
		being.RecordAuditEventDetail(memory.AuditEvent{
			TraceID:       jobID,
			ParentTraceID: parentTraceID,
			RootTraceID:   rootTraceID,
			Category:      "job",
			Action:        "background_exec_finish",
			Channel:       channelID,
			ActorID:       triggerActorID,
			ActorName:     triggerActor,
			Target:        jobID,
			Status:        auditStatus,
			DurationMs:    endedAt.Sub(started).Milliseconds(),
			Summary:       fmt.Sprintf("background_exec %s (exit=%d)", status, exitCode),
			Timestamp:     endedAt,
		}, map[string]any{"exit_code": exitCode, "command": cmdStr, "output_preview": memory.SanitizeAuditText(out, 1024)})
		summary := fmt.Sprintf("job_id=%s | status=%s | exit_code=%d\n命令：%s\n输出：\n%s", jobID, status, exitCode, cmdStr, out)
		being.FinishBackgroundJob(jobID)
		meta := map[string]any{
			"parent_trace_id": jobID,
			"root_trace_id":   rootTraceID,
		}
		if len(triggerActors) > 0 {
			meta["trigger_actors"] = triggerActors
		}
		being.Submit(core.Event{
			ID:          "jobdone:" + jobID,
			Source:      "job",
			Channel:     channelID,
			Actor:       core.Actor{ID: "system", Name: "background_exec"},
			Kind:        "job_done",
			Content:     summary,
			DirectReply: directTrigger,
			Timestamp:   time.Now().UTC(),
			Meta:        meta,
		})
	}()

	return core.ToolResult{Output: fmt.Sprintf("已提交后台任务 %s，完成后会自动唤醒你。", jobID)}
}

type loadToolsTool struct{}

func (t *loadToolsTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "load_tools",
			Description: "查阅按需扩展工具包（如 phone、browser、arxiv-research、hermes、gacha、workspace、media、world）的完整工具名与参数说明，随后用 call_extension 调用，不破坏提示词缓存。",
			Parameters: schema(map[string]any{
				"groups": map[string]any{"type": "array", "items": map[string]any{"type": "string"}, "description": "要查阅的工具包名称列表，如 [\"phone\"]、[\"browser\"]、[\"world\"]、[\"media\"]"},
			}, "groups"),
		},
	}
}

func (t *loadToolsTool) Execute(_ context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Groups []string `json:"groups"`
	}
	if err := json.Unmarshal(raw, &args); err != nil || len(args.Groups) == 0 {
		return core.ToolResult{Output: "groups 不能为空", IsError: true}
	}
	matched, unknown := tc.Being.Tools.ResolveGroupNames(args.Groups)
	if len(matched) == 0 {
		var avail []string
		for _, g := range tc.Being.Tools.DeferredGroups() {
			avail = append(avail, g.Name)
		}
		return core.ToolResult{
			Output:  fmt.Sprintf("未找到工具包 %v，可用扩展包：%s", unknown, strings.Join(avail, "、")),
			IsError: true,
		}
	}
	if tc.LoadedGroups == nil {
		tc.LoadedGroups = make(map[string]bool)
	}
	for _, g := range matched {
		tc.LoadedGroups[g] = true
	}
	spec := tc.Being.Tools.FormatGroupsSpec(matched, tc.ExcludedTools)
	out := "已展开以下扩展工具包参数说明，请直接通过 `call_extension(tool=\"<工具名>\", arguments={...})` 调用：\n\n" + spec
	if len(unknown) > 0 {
		out += fmt.Sprintf("\n\n（未识别：%v）", unknown)
	}
	return core.ToolResult{Output: out}
}

type callExtensionTool struct{}

func (t *callExtensionTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "call_extension",
			Description: "调用按需扩展工具包中的任意工具（先通过 load_tools 或上下文预披露确认工具名与参数）。使用本工具代理执行可保持工具表静态不变，避免清空 KV 缓存。",
			Parameters: schema(map[string]any{
				"tool":      map[string]any{"type": "string", "description": "目标扩展工具完整名称，如 mcp_gacha_gacha、mcp_phone_app、watch_video、file_read"},
				"arguments": map[string]any{"type": "object", "description": "传给目标工具的参数 JSON 对象；无参数时传 {} 或省略"},
			}, "tool"),
		},
	}
}

func (t *callExtensionTool) Execute(ctx context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Tool      string          `json:"tool"`
		Arguments json.RawMessage `json:"arguments"`
	}
	if err := json.Unmarshal(raw, &args); err != nil {
		return core.ToolResult{Output: fmt.Sprintf("invalid call_extension arguments: %v", err), IsError: true}
	}
	name := strings.TrimSpace(args.Tool)
	if name == "" {
		return core.ToolResult{Output: "tool 不能为空", IsError: true}
	}
	if name == "call_extension" {
		return core.ToolResult{Output: "禁止递归调用 call_extension", IsError: true}
	}
	if tc.ExcludedTools != nil && tc.ExcludedTools[name] {
		return core.ToolResult{
			Output: "后台分身不能直接调用该工具，请把结果写进最终摘要交回主意识处理。",
		}
	}
	rawArgs := strings.TrimSpace(string(args.Arguments))
	if rawArgs == "" || rawArgs == "null" {
		rawArgs = "{}"
	}
	return tc.Being.Tools.Execute(ctx, tc, name, rawArgs)
}

type spawnTaskTool struct{}

func (t *spawnTaskTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "spawn_task",
			Description: "派出一个后台异步任务分身去执行耗时较长的多步任务（如深度上网搜图/查资料、翻多个网页、查论文、看手机、批量处理文件等），立刻释放聊天主循环让你能正常陪群里聊天。若任务需要浏览器/手机/论文/小墨等扩展能力，直接通过 tool_groups 预挂载，分身启动即可用。",
			Parameters: schema(map[string]any{
				"goal":        map[string]any{"type": "string", "description": "明确的任务目标（要查什么、找什么、做到什么程度、结果存哪里）"},
				"context":     map[string]any{"type": "string", "description": "可选：必要的对话背景、群友要求或本地参考文件路径"},
				"tool_groups":     map[string]any{"type": "array", "items": map[string]any{"type": "string"}, "description": "可选：需要预挂载给后台分身的扩展工具包（如 [\"browser\"]、[\"arxiv-research\"]、[\"phone\"]、[\"hermes\"]）"},
				"max_steps":       map[string]any{"type": "integer", "description": "可选：后台分身最大工具步数（默认 18，最大 25）"},
				"timeout_seconds": map[string]any{"type": "integer", "description": "可选：后台任务超时秒数（默认 600，最大 1200，复杂动画/建模/长调研可适当调高）"},
			}, "goal"),
		},
	}
}

func (t *spawnTaskTool) Execute(_ context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Goal           string   `json:"goal"`
		Context        string   `json:"context"`
		ToolGroups     []string `json:"tool_groups"`
		MaxSteps       int      `json:"max_steps"`
		TimeoutSeconds int      `json:"timeout_seconds"`
	}
	if err := json.Unmarshal(raw, &args); err != nil || strings.TrimSpace(args.Goal) == "" {
		return core.ToolResult{Output: "goal 不能为空", IsError: true}
	}
	if !tc.Being.AcquireBackgroundSlot() {
		return core.ToolResult{Output: "后台并发任务已满，请等现有后台任务完成后再派新任务", IsError: true}
	}
	taskID := fmt.Sprintf("task-%d", time.Now().UnixNano())
	targetCh := tc.TriggerChannel
	if targetCh == "" {
		targetCh = "internal"
	}
	var timeout time.Duration
	if args.TimeoutSeconds > 0 {
		timeout = time.Duration(args.TimeoutSeconds) * time.Second
	}
	req := core.BackgroundTaskRequest{
		TaskID:          taskID,
		Goal:            strings.TrimSpace(args.Goal),
		Context:         strings.TrimSpace(args.Context),
		TargetChannel:   targetCh,
		TriggerActor:    tc.TriggerActor,
		TriggerActorID:  tc.TriggerActorID,
		TriggerActors:   append([]string(nil), tc.TriggerActors...),
		TriggerIsMaster: tc.TriggerIsMaster,
		DirectTrigger:   tc.DirectTrigger,
		ToolGroups:      args.ToolGroups,
		MaxSteps:        args.MaxSteps,
		Timeout:         timeout,
		ParentTraceID:   tc.TraceID,
		RootTraceID:     tc.RootTraceID,
	}
	tc.Being.TrackBackgroundJob(core.ActiveBackgroundJob{
		ID:        taskID,
		Kind:      "spawn_task",
		Channel:   targetCh,
		Summary:   req.Goal,
		StartedAt: time.Now().UTC(),
	})
	go tc.Being.RunBackgroundTask(req)
	return core.ToolResult{
		Output:  fmt.Sprintf("已派后台分身执行任务 %s，主循环已释放，完成后会自动把结果带回 %s。", taskID, targetCh),
		EndTurn: tc.SentCount > 0,
	}
}

func runShellCommand(ctx context.Context, homeDir, command string) (string, int, error) {
	return core.RunShellCommand(ctx, homeDir, command)
}

func buildShellEnv(homeDir string) []string {
	return core.BuildShellEnv(homeDir)
}

// ---------------------------------------------------------------------------
// 3. file_read / file_write / file_list ($HOME)
// ---------------------------------------------------------------------------

type fileReadTool struct{}

func (t *fileReadTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "file_read",
			Description: "读取你家目录（$HOME）里的文本文件。",
			Parameters: schema(map[string]any{
				"path":      map[string]any{"type": "string", "description": "相对 $HOME 或 ~/ 开头的路径"},
				"max_chars": map[string]any{"type": "integer", "description": "最大读取字符数（默认 12000）"},
			}, "path"),
		},
	}
}

func (t *fileReadTool) Execute(_ context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Path     string `json:"path"`
		MaxChars int    `json:"max_chars"`
	}
	if err := json.Unmarshal(raw, &args); err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	full, err := resolveHomePath(tc.Being.Config.HomeDir, args.Path)
	if err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	b, err := os.ReadFile(full)
	if err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	limit := args.MaxChars
	if limit <= 0 || limit > 30000 {
		limit = 12000
	}
	text := string(b)
	if r := []rune(text); len(r) > limit {
		text = string(r[:limit]) + "\n...(文件过长已截断)"
	}
	return core.ToolResult{Output: text}
}

type fileWriteTool struct{}

func (t *fileWriteTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "file_write",
			Description: "写入或追加内容到你家目录（$HOME）里的文件。",
			Parameters: schema(map[string]any{
				"path":    map[string]any{"type": "string", "description": "相对 $HOME 或 ~/ 开头的路径"},
				"content": map[string]any{"type": "string", "description": "要写入的文本内容"},
				"append":  map[string]any{"type": "boolean", "description": "true 为追加，false 为覆盖（默认 false）"},
			}, "path", "content"),
		},
	}
}

func (t *fileWriteTool) Execute(_ context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Path    string `json:"path"`
		Content string `json:"content"`
		Append  bool   `json:"append"`
	}
	if err := json.Unmarshal(raw, &args); err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	full, err := resolveHomePath(tc.Being.Config.HomeDir, args.Path)
	if err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	if err := os.MkdirAll(filepath.Dir(full), 0o755); err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	if args.Append {
		f, err := os.OpenFile(full, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
		if err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		_, err = f.WriteString(args.Content)
		_ = f.Close()
		if err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
	} else {
		if err := os.WriteFile(full, []byte(args.Content), 0o644); err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
	}
	return core.ToolResult{Output: fmt.Sprintf("已写入 %s (%d 字节)", args.Path, len(args.Content))}
}

type fileListTool struct{}

func (t *fileListTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "file_list",
			Description: "列出你家目录（$HOME）中某个子目录的内容。",
			Parameters: schema(map[string]any{
				"path": map[string]any{"type": "string", "description": "子目录路径，留空列 $HOME 根目录"},
			}),
		},
	}
}

func (t *fileListTool) Execute(_ context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Path string `json:"path"`
	}
	_ = json.Unmarshal(raw, &args)
	full, err := resolveHomePath(tc.Being.Config.HomeDir, args.Path)
	if err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	entries, err := os.ReadDir(full)
	if err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	var lines []string
	for _, e := range entries {
		if strings.HasPrefix(e.Name(), ".") {
			continue
		}
		if e.IsDir() {
			lines = append(lines, e.Name()+"/")
		} else if info, err := e.Info(); err == nil {
			lines = append(lines, fmt.Sprintf("%s (%dB)", e.Name(), info.Size()))
		}
	}
	if len(lines) == 0 {
		return core.ToolResult{Output: "(空目录)"}
	}
	return core.ToolResult{Output: strings.Join(lines, "\n")}
}

// ---------------------------------------------------------------------------
// 4. memory_read / memory_write / search_history
// ---------------------------------------------------------------------------

type memoryReadTool struct{}

func (t *memoryReadTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "memory_read",
			Description: "读取你自己的记忆或技能文档（路径须为 MEMORY.md、memory/* 或 skills/*）。读较长名册（如 acquaintances.md）时可传 query 只检索相关人或关键词，支持用 | 或逗号一次查多个关键词（如 \"Yuki|柚子|临雀\"），省上下文。",
			Parameters: schema(map[string]any{
				"path":  map[string]any{"type": "string", "description": "如 MEMORY.md、memory/people/linque.md、memory/people/acquaintances.md、memory/ongoing.md、skills/xxx.md"},
				"query": map[string]any{"type": "string", "description": "可选：只返回包含该关键词/人名/QQ号的行；支持用 |、逗号或空格一次查多个关键词（OR 匹配，不区分大小写）"},
			}, "path"),
		},
	}
}

func (t *memoryReadTool) Execute(_ context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Path  string `json:"path"`
		Query string `json:"query"`
	}
	if err := json.Unmarshal(raw, &args); err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	content, err := tc.Being.Workspace.ReadNote(args.Path)
	if err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	rawQ := strings.TrimSpace(args.Query)
	if rawQ == "" {
		return core.ToolResult{Output: content}
	}
	lines := strings.Split(content, "\n")
	terms, explicitMulti := splitMemoryQueryTerms(rawQ)
	if !explicitMulti {
		// Try exact single-phrase match first; if zero hits and query has multiple words,
		// fall back to whitespace-separated OR terms (e.g. "Yuki 柚子").
		matched, _ := matchLinesByTerms(lines, []string{rawQ})
		if len(matched) > 0 {
			return core.ToolResult{Output: strings.Join(matched, "\n")}
		}
		if fields := splitWhitespaceTerms(rawQ); len(fields) > 1 {
			terms = fields
		} else {
			return core.ToolResult{Output: fmt.Sprintf("在 %s 中未找到包含 %q 的记录。", args.Path, args.Query)}
		}
	}
	matched, missing := matchLinesByTerms(lines, terms)
	if len(matched) == 0 {
		return core.ToolResult{Output: fmt.Sprintf("在 %s 中未找到包含 %q 的记录。", args.Path, args.Query)}
	}
	out := strings.Join(matched, "\n")
	if len(missing) > 0 && len(terms) > 1 {
		out += fmt.Sprintf("\n（注：未在 %s 中找到：%s）", args.Path, strings.Join(missing, "、"))
	}
	return core.ToolResult{Output: out}
}

func splitMemoryQueryTerms(raw string) ([]string, bool) {
	if !strings.ContainsAny(raw, "|｜,，、;；") {
		return []string{strings.TrimSpace(raw)}, false
	}
	parts := strings.FieldsFunc(raw, func(r rune) bool {
		switch r {
		case '|', '｜', ',', '，', '、', ';', '；', '\n':
			return true
		default:
			return false
		}
	})
	return dedupeTerms(parts), true
}

func splitWhitespaceTerms(raw string) []string {
	return dedupeTerms(strings.Fields(raw))
}

func dedupeTerms(parts []string) []string {
	seen := make(map[string]bool, len(parts))
	out := make([]string, 0, len(parts))
	for _, p := range parts {
		p = strings.TrimSpace(p)
		if p == "" {
			continue
		}
		lk := strings.ToLower(p)
		if seen[lk] {
			continue
		}
		seen[lk] = true
		out = append(out, p)
	}
	return out
}

func matchLinesByTerms(lines []string, terms []string) (matched []string, missing []string) {
	lowerTerms := make([]string, len(terms))
	hitTerm := make([]bool, len(terms))
	for i, t := range terms {
		lowerTerms[i] = strings.ToLower(t)
	}
	for _, line := range lines {
		ll := strings.ToLower(line)
		lineMatched := false
		for i, lt := range lowerTerms {
			if lt != "" && strings.Contains(ll, lt) {
				hitTerm[i] = true
				lineMatched = true
			}
		}
		if lineMatched {
			matched = append(matched, line)
		}
	}
	for i, t := range terms {
		if !hitTerm[i] {
			missing = append(missing, t)
		}
	}
	return matched, missing
}

type memoryWriteTool struct{}

func (t *memoryWriteTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "memory_write",
			Description: "更新或追加你自己的记忆、惦记本或技能文档（MEMORY.md、memory/mind.md、memory/people/*.md 或 skills/*）。长期重要事实与关系记在 MEMORY.md 或 memory/people/*；临时冒出、想悄悄筹备或改天跟进的小念头随手记在 memory/mind.md（定期划掉已完成或不再挂念的条目，保持精简）。",
			Parameters: schema(map[string]any{
				"path":    map[string]any{"type": "string", "description": "如 MEMORY.md、memory/mind.md、memory/people/linque.md、skills/xxx.md"},
				"content": map[string]any{"type": "string", "description": "Markdown 内容"},
				"append":  map[string]any{"type": "boolean", "description": "true 追加，false 覆盖（默认 false）"},
			}, "path", "content"),
		},
	}
}

func (t *memoryWriteTool) Execute(_ context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Path    string `json:"path"`
		Content string `json:"content"`
		Append  bool   `json:"append"`
	}
	if err := json.Unmarshal(raw, &args); err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	if err := tc.Being.Workspace.WriteNote(args.Path, args.Content, args.Append); err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	return core.ToolResult{Output: "已保存记忆: " + args.Path}
}

type searchHistoryTool struct{}

func (t *searchHistoryTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "search_history",
			Description: "全文检索过去的对话与事件归档（结果带 #seq 编号并自动附带图片/文件缓存路径；支持空格 AND、| OR 检索，按发言人/通道/时间区间筛选，或传 around_seq 回看某条记录在同通道内的前后完整上下文）。",
			Parameters: schema(map[string]any{
				"query":      map[string]any{"type": "string", "description": "检索关键词（空格分隔表示同时包含 AND，| 分隔表示任一包含 OR，如 \"倒闭|退出市场|出局\" 或 \"Claude 倒闭|出局\"；按人/时间/has_media/around_seq 筛选可留空）"},
				"actor":      map[string]any{"type": "string", "description": "可选：按发言人昵称或 QQ 号筛选"},
				"channel":    map[string]any{"type": "string", "description": "可选：限定某个通道"},
				"since_days": map[string]any{"type": "integer", "description": "可选：仅查最近 N 天内的记录（如 7 / 30）"},
				"after":      map[string]any{"type": "string", "description": "可选：起始时间（含），支持 YYYY-MM-DD 或 YYYY-MM-DD HH:MM（按本地时区）"},
				"before":     map[string]any{"type": "string", "description": "可选：截止时间（含），支持 YYYY-MM-DD 或 YYYY-MM-DD HH:MM（按本地时区）"},
				"around_seq": map[string]any{"type": "integer", "description": "可选：传入检索结果里的 #seq 编号，按时间正序回看该条记录在同通道内的前后上下文（默认前后各 8 条，可用 limit 调整总条数）"},
				"has_media":  map[string]any{"type": "boolean", "description": "可选：设为 true 时只返回附带图片/表情包/文件的记录（找群友发过的图一步到位）"},
				"limit":      map[string]any{"type": "integer", "description": "返回条数（默认 15，最大 40）"},
			}),
		},
	}
}

func (t *searchHistoryTool) Execute(_ context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Query     string `json:"query"`
		Actor     string `json:"actor"`
		Channel   string `json:"channel"`
		SinceDays int    `json:"since_days"`
		After     string `json:"after"`
		Before    string `json:"before"`
		AroundSeq int64  `json:"around_seq"`
		HasMedia  bool   `json:"has_media"`
		Limit     int    `json:"limit"`
	}
	if err := json.Unmarshal(raw, &args); err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	loc := tc.Being.Config.Location()
	if loc == nil {
		loc = time.Local
	}

	var (
		items []memory.HistoryEntry
		err   error
	)
	if args.AroundSeq > 0 {
		radius := 8
		if args.Limit > 0 {
			radius = args.Limit / 2
			if radius < 1 {
				radius = 1
			}
			if radius > 20 {
				radius = 20
			}
		}
		items, err = tc.Being.Store.EventWindowAroundSeq(args.AroundSeq, radius)
		if err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		if ch := strings.TrimSpace(args.Channel); ch != "" && len(items) > 0 && items[0].Channel != ch {
			items = nil
		}
	} else {
		var since, until time.Time
		if strings.TrimSpace(args.After) != "" {
			since, err = parseHistoryTimeBound(args.After, loc, false)
			if err != nil {
				return core.ToolResult{Output: err.Error(), IsError: true}
			}
		} else if args.SinceDays > 0 {
			since = time.Now().UTC().Add(-time.Duration(args.SinceDays) * 24 * time.Hour)
		}
		if strings.TrimSpace(args.Before) != "" {
			until, err = parseHistoryTimeBound(args.Before, loc, true)
			if err != nil {
				return core.ToolResult{Output: err.Error(), IsError: true}
			}
		}
		if !since.IsZero() && !until.IsZero() && !until.After(since) {
			return core.ToolResult{Output: "时间范围无效：after 必须早于或等于 before", IsError: true}
		}
		limit := args.Limit
		if limit <= 0 {
			limit = 15
		} else if limit > 40 {
			limit = 40
		}
		items, err = tc.Being.Store.SearchHistoryWithOptions(memory.HistorySearchOptions{
			Query:    args.Query,
			Channel:  args.Channel,
			Actor:    args.Actor,
			Since:    since,
			Until:    until,
			HasMedia: args.HasMedia,
			Limit:    limit,
		})
		if err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
	}
	if len(items) == 0 {
		return core.ToolResult{Output: "没有找到相关历史记录。"}
	}
	var lines []string
	for _, h := range items {
		who := h.ActorName
		if who == "" {
			who = h.ActorID
		}
		body := strings.TrimSpace(h.Content)
		if mediaNote := formatSearchMedia(h.MediaJSON); mediaNote != "" {
			if body != "" {
				body += " " + mediaNote
			} else {
				body = mediaNote
			}
		}
		if h.Seq > 0 {
			lines = append(lines, fmt.Sprintf("[#%d | %s | %s | %s] %s", h.Seq, h.Timestamp.In(loc).Format("2006-01-02 15:04"), h.Channel, who, body))
		} else {
			lines = append(lines, fmt.Sprintf("[%s | %s | %s] %s", h.Timestamp.In(loc).Format("2006-01-02 15:04"), h.Channel, who, body))
		}
	}
	return core.ToolResult{Output: strings.Join(lines, "\n")}
}

func parseHistoryTimeBound(raw string, loc *time.Location, upper bool) (time.Time, error) {
	s := strings.TrimSpace(strings.ReplaceAll(raw, "/", "-"))
	if s == "" {
		return time.Time{}, nil
	}
	if t, err := time.Parse(time.RFC3339Nano, s); err == nil {
		if upper {
			if t.Nanosecond() == 0 {
				return t.Add(time.Second), nil
			}
			return t.Add(time.Nanosecond), nil
		}
		return t, nil
	}
	for _, layout := range []string{"2006-01-02 15:04:05", "2006-01-02T15:04:05"} {
		if t, err := time.ParseInLocation(layout, s, loc); err == nil {
			if upper {
				return t.Add(time.Second), nil
			}
			return t, nil
		}
	}
	for _, layout := range []string{"2006-01-02 15:04", "2006-01-02T15:04"} {
		if t, err := time.ParseInLocation(layout, s, loc); err == nil {
			if upper {
				return t.Add(time.Minute), nil
			}
			return t, nil
		}
	}
	if t, err := time.ParseInLocation("2006-01-02", s, loc); err == nil {
		if upper {
			return t.AddDate(0, 0, 1), nil
		}
		return t, nil
	}
	return time.Time{}, fmt.Errorf("时间格式无效 %q，请使用 YYYY-MM-DD 或 YYYY-MM-DD HH:MM", raw)
}

func formatSearchMedia(mediaJSON string) string {
	trimmed := strings.TrimSpace(mediaJSON)
	if trimmed == "" || trimmed == "[]" || trimmed == "null" {
		return ""
	}
	var items []core.MediaAttachment
	if err := json.Unmarshal([]byte(trimmed), &items); err != nil || len(items) == 0 {
		return ""
	}
	var notes []string
	for _, m := range items {
		switch m.Kind {
		case "image":
			if m.Path != "" {
				notes = append(notes, fmt.Sprintf("[图片: %s]", m.Path))
			}
		case "sticker":
			capText := strings.TrimSpace(m.Caption)
			if capText == "" {
				capText = "动画表情"
			}
			if m.Path != "" {
				notes = append(notes, fmt.Sprintf("[表情包: %s | 缓存: %s]", capText, m.Path))
			} else {
				notes = append(notes, fmt.Sprintf("[表情包: %s]", capText))
			}
		case "file":
			if m.Path != "" {
				notes = append(notes, fmt.Sprintf("[文件: %s | 路径: %s]", m.Name, m.Path))
			} else if m.Name != "" {
				notes = append(notes, fmt.Sprintf("[文件: %s]", m.Name))
			}
		}
	}
	return strings.Join(notes, " ")
}

// ---------------------------------------------------------------------------
// 5. schedule_wake / cancel_wake
// ---------------------------------------------------------------------------

type scheduleWakeTool struct{}

func (t *scheduleWakeTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name: "schedule_wake",
			Description: "给自己定一个一次性或持久化的周期自唤醒（支持传已有 id 原地修改，永不因单次失败断链）。" +
				"既可以用来记下你自己想在未来某个时间点做的事（如准点祝福、悄悄准备惊喜、过一会儿再回来看看某件事或自己写的定时抓取脚本），也可以替群友定提醒或周期任务。" +
				"可选配 exec_cmd 到点自动执行脚本或内置命令（如 `albedo fetch qqnews -channel tech -limit 12`）：" +
				"exec_mode=attach 会把命令结果直接附在唤醒消息里叫醒你思考；" +
				"exec_mode=direct_card 会零模型直接渲染「快讯小卡片 PNG + 带链接合并转发」发到目标通道，并把完整编号/标题/链接写入聊天历史方便后续追问。",
			Parameters: schema(map[string]any{
				"id":         map[string]any{"type": "string", "description": "可选：已有待触发 wake ID；传入时原地更新该任务（改时间、周期、命令或备注）"},
				"in_minutes": map[string]any{"type": "integer", "description": "多少分钟后首次触发（1 到 10080），与 at / recur 配合或三选一"},
				"at":         map[string]any{"type": "string", "description": "首次触发的本地时间（如 2026-12-27 08:00 或 21:00）；若已设 recur 可省略，自动算下一个整点"},
				"recur":      map[string]any{"type": "string", "description": "可选持久化周期规则（按本地时区）：daily@08:00,10:00,12:00,14:00,16:00,18:00、every:2h、或 5 段 cron（如 0 8-18/2 * * *）。传 none 可清除周期"},
				"exec_cmd":   map[string]any{"type": "string", "description": "可选：到点自动执行的 shell 命令（如 albedo fetch qqnews -channel tech -limit 12）；传 none 可清除"},
				"exec_mode":  map[string]any{"type": "string", "enum": []string{"attach", "direct_card"}, "description": "配合 exec_cmd 使用：attach（默认，附带脚本输出唤醒你）或 direct_card（零 LLM 解析快讯 JSON 直发小卡片+带链接合并转发）"},
				"note":       map[string]any{"type": "string", "description": "到点后你想看什么、做什么，或该周期任务的简要说明"},
				"channel":    map[string]any{"type": "string", "description": "可选：关联或投递通道 ID（留空则沿用当前通道或 internal）"},
			}),
		},
	}
}

func (t *scheduleWakeTool) Execute(_ context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		ID        string  `json:"id"`
		InMinutes int     `json:"in_minutes"`
		At        string  `json:"at"`
		Recur     *string `json:"recur"`
		ExecCmd   *string `json:"exec_cmd"`
		ExecMode  *string `json:"exec_mode"`
		Note      string  `json:"note"`
		Channel   string  `json:"channel"`
	}
	if err := json.Unmarshal(raw, &args); err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}

	loc := tc.Being.Config.Location()
	nowLocal := time.Now().In(loc)

	pending, _ := tc.Being.Store.ListPendingWakes()
	updateID := strings.TrimSpace(args.ID)
	var existing *memory.Wake
	if updateID != "" {
		for i := range pending {
			if pending[i].ID == updateID {
				w := pending[i]
				existing = &w
				break
			}
		}
		if existing == nil {
			return core.ToolResult{Output: "未找到待触发的唤醒 ID: " + updateID, IsError: true}
		}
	}

	note := strings.TrimSpace(args.Note)
	if note == "" && existing != nil {
		note = existing.Note
	}
	if note == "" {
		return core.ToolResult{Output: "note 不能为空", IsError: true}
	}

	recur := ""
	if existing != nil {
		recur = existing.RecurRule
	}
	if args.Recur != nil {
		r := strings.TrimSpace(*args.Recur)
		if strings.EqualFold(r, "none") || strings.EqualFold(r, "off") {
			recur = ""
		} else {
			recur = r
		}
	}

	execCmd := ""
	if existing != nil {
		execCmd = existing.ExecCmd
	}
	if args.ExecCmd != nil {
		c := strings.TrimSpace(*args.ExecCmd)
		if strings.EqualFold(c, "none") || strings.EqualFold(c, "off") {
			execCmd = ""
		} else {
			execCmd = c
		}
	}

	execMode := ""
	if existing != nil {
		execMode = existing.ExecMode
	}
	if args.ExecMode != nil {
		execMode = strings.ToLower(strings.TrimSpace(*args.ExecMode))
	}
	if execCmd == "" {
		execMode = ""
	} else if execMode == "" {
		execMode = "attach"
	}
	if execMode != "" && execMode != "attach" && execMode != "direct_card" {
		return core.ToolResult{Output: "exec_mode 仅支持 attach 或 direct_card", IsError: true}
	}

	ch := strings.TrimSpace(args.Channel)
	if ch == "" && existing != nil {
		ch = existing.Channel
	}
	if ch == "" {
		ch = tc.TriggerChannel
	}
	if ch == "" {
		ch = "internal"
	}

	if execMode == "direct_card" {
		if ch == "" || ch == "internal" {
			return core.ToolResult{Output: "direct_card 模式需要明确的投递通道（如 qq:group:... 或 qq:private:...）", IsError: true}
		}
		if !isAllowedDirectCardChannel(tc.Being.Config, ch) {
			return core.ToolResult{Output: fmt.Sprintf("通道 %s 不在允许投递的白名单内", ch), IsError: true}
		}
		activeCards := 0
		for _, p := range pending {
			if existing != nil && p.ID == existing.ID {
				continue
			}
			if p.Channel == ch && strings.EqualFold(strings.TrimSpace(p.ExecMode), "direct_card") {
				activeCards++
			}
		}
		if activeCards >= 3 {
			return core.ToolResult{Output: fmt.Sprintf("通道 %s 已有 %d 个定时快讯任务（上限 3 个），请先取消或原地修改现有任务", ch, activeCards), IsError: true}
		}
	}

	if recur != "" {
		if err := memory.ValidateRecurRule(recur); err != nil {
			return core.ToolResult{Output: "周期规则不合法: " + err.Error(), IsError: true}
		}
		minGap, err := memory.MinRecurGap(recur, nowLocal, loc)
		if err != nil {
			return core.ToolResult{Output: "无法计算周期触发间隔: " + err.Error(), IsError: true}
		}
		requiredGap := 10 * time.Minute
		if execMode == "direct_card" {
			requiredGap = 30 * time.Minute
		}
		if minGap < requiredGap {
			return core.ToolResult{Output: fmt.Sprintf("周期触发间隔过短（最短仅 %s，要求至少 %s），请放宽频率防刷屏", minGap.Round(time.Second), requiredGap), IsError: true}
		}
	}

	var due time.Time
	if args.InMinutes > 0 {
		if args.InMinutes > 10080 {
			args.InMinutes = 10080
		}
		due = nowLocal.Add(time.Duration(args.InMinutes) * time.Minute)
	} else if strings.TrimSpace(args.At) != "" {
		parsed, err := parseLocalTime(strings.TrimSpace(args.At), nowLocal)
		if err != nil {
			return core.ToolResult{Output: "无法解析时间: " + err.Error(), IsError: true}
		}
		due = parsed
	} else if recur != "" {
		nextDue, err := memory.NextOccurrence(recur, nowLocal, loc)
		if err != nil || nextDue.IsZero() {
			return core.ToolResult{Output: "无法根据周期规则计算下次触发时间", IsError: true}
		}
		due = nextDue.In(loc)
	} else if existing != nil {
		due = existing.DueAt.In(loc)
	} else {
		return core.ToolResult{Output: "请提供 in_minutes、at 或 recur 周期规则", IsError: true}
	}

	if existing == nil && tc.Being.Config.Guard.MaxDailyWakes > 0 {
		since := time.Now().UTC().Add(-24 * time.Hour)
		if count, err := tc.Being.Store.CountWakesSince(since); err == nil && count >= tc.Being.Config.Guard.MaxDailyWakes {
			return core.ToolResult{Output: "24 小时内自唤醒次数已达上限，请先完成现有计划再排新的", IsError: true}
		}
	}

	id := updateID
	createdAt := time.Now().UTC()
	if existing != nil {
		createdAt = existing.CreatedAt
	} else {
		id = fmt.Sprintf("wake-%d", time.Now().UnixNano()%1_000_000_000)
	}
	if err := tc.Being.Store.ScheduleWake(memory.Wake{
		ID:        id,
		DueAt:     due.UTC(),
		Channel:   ch,
		Note:      note,
		Status:    "pending",
		CreatedAt: createdAt,
		RecurRule: recur,
		ExecCmd:   execCmd,
		ExecMode:  execMode,
	}); err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	tc.Being.NotifyWake()

	action := "schedule"
	verb := "已定好唤醒"
	if existing != nil {
		action = "update"
		verb = "已更新唤醒"
	}
	tc.Being.RecordAuditEventDetail(memory.AuditEvent{
		TraceID:     tc.TraceID,
		RootTraceID: tc.RootTraceID,
		Category:    "wake",
		Action:      action,
		Channel:     ch,
		ActorID:     tc.TriggerActorID,
		ActorName:   tc.TriggerActor,
		Target:      id,
		Status:      "ok",
		Summary:     fmt.Sprintf("%s wake %s for %s (recur=%q mode=%q): %s", action, id, due.In(loc).Format("2006-01-02 15:04"), recur, execMode, memory.SanitizeAuditText(note, 140)),
	}, map[string]any{
		"due_at":     due.UTC().Format(time.RFC3339),
		"channel":    ch,
		"recur_rule": recur,
		"exec_cmd":   execCmd,
		"exec_mode":  execMode,
	})

	var desc strings.Builder
	fmt.Fprintf(&desc, "%s %s，下次触发：%s（通道 %s", verb, id, due.In(loc).Format("2006-01-02 15:04"), ch)
	if recur != "" {
		desc.WriteString("，周期 " + recur)
	}
	if execCmd != "" {
		desc.WriteString("，模式 " + execMode)
	}
	desc.WriteString("）。")
	return core.ToolResult{Output: desc.String()}
}

func isAllowedDirectCardChannel(cfg *config.Config, ch string) bool {
	if cfg == nil || !cfg.NapCat.Enabled {
		return true
	}
	if strings.HasPrefix(ch, "qq:group:") {
		if len(cfg.NapCat.AllowedGroups) == 0 {
			return true
		}
		gid := strings.TrimPrefix(ch, "qq:group:")
		for _, g := range cfg.NapCat.AllowedGroups {
			if strings.TrimSpace(g) == gid {
				return true
			}
		}
		return false
	}
	if strings.HasPrefix(ch, "qq:private:") {
		if cfg.NapCat.AllowAllPrivate || len(cfg.NapCat.AllowedPrivate) == 0 {
			return true
		}
		uid := strings.TrimPrefix(ch, "qq:private:")
		if uid == strings.TrimSpace(cfg.NapCat.MasterID) {
			return true
		}
		for _, u := range cfg.NapCat.AllowedPrivate {
			if strings.TrimSpace(u) == uid {
				return true
			}
		}
		return false
	}
	return true
}

type cancelWakeTool struct{}

func (t *cancelWakeTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "cancel_wake",
			Description: "取消一个尚未触发的待唤醒备忘。",
			Parameters: schema(map[string]any{
				"id": map[string]any{"type": "string", "description": "要取消的 wake ID"},
			}, "id"),
		},
	}
}

func (t *cancelWakeTool) Execute(_ context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		ID string `json:"id"`
	}
	if err := json.Unmarshal(raw, &args); err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	ok, err := tc.Being.Store.CancelWake(strings.TrimSpace(args.ID))
	if err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	if !ok {
		return core.ToolResult{Output: "未找到待触发的唤醒: " + args.ID, IsError: true}
	}
	tc.Being.RecordAuditEventDetail(memory.AuditEvent{
		TraceID:     tc.TraceID,
		RootTraceID: tc.RootTraceID,
		Category:    "wake",
		Action:      "cancel",
		Channel:     tc.TriggerChannel,
		ActorID:     tc.TriggerActorID,
		ActorName:   tc.TriggerActor,
		Target:      strings.TrimSpace(args.ID),
		Status:      "ok",
		Summary:     "cancelled wake " + strings.TrimSpace(args.ID),
	}, nil)
	return core.ToolResult{Output: "已取消唤醒: " + args.ID}
}

func parseLocalTime(s string, now time.Time) (time.Time, error) {
	loc := now.Location()
	for _, layout := range []string{"2006-01-02 15:04:05", "2006-01-02 15:04", time.RFC3339} {
		if t, err := time.ParseInLocation(layout, s, loc); err == nil {
			return t, nil
		}
	}
	if t, err := time.ParseInLocation("15:04", s, loc); err == nil {
		cand := time.Date(now.Year(), now.Month(), now.Day(), t.Hour(), t.Minute(), 0, 0, loc)
		if !cand.After(now) {
			cand = cand.Add(24 * time.Hour)
		}
		return cand, nil
	}
	return time.Time{}, fmt.Errorf("unsupported format %q (use YYYY-MM-DD HH:MM or HH:MM)", s)
}
