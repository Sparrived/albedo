package core

import (
	"context"
	"fmt"
	"strings"
	"time"

	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

// BackgroundTaskRequest describes an isolated async ReAct worker task that runs
// concurrently off the main single-writer chat loop so long research/browsing/drawing
// tasks never block group conversations.
type BackgroundTaskRequest struct {
	TaskID          string
	Goal            string
	Context         string
	TargetChannel   string
	TriggerActor    string
	TriggerActorID  string
	TriggerActors   []string
	TriggerIsMaster bool
	DirectTrigger   bool
	ToolGroups      []string // optional deferred MCP tool groups to pre-load on step 0
	MaxSteps        int
	Timeout         time.Duration
	Continuation    []llm.Message // optional foreground transcript, including completed tool results
	ParentTraceID   string        // originating turn trace ID
	RootTraceID     string        // root causal trace ID
}

// RunBackgroundTask executes an async sub-agent ReAct loop and submits a job_done
// event back to the Being when finished. Caller must reserve a slot with
// AcquireBackgroundSlot() prior to invoking RunBackgroundTask.
func (b *Being) RunBackgroundTask(req BackgroundTaskRequest) {
	defer b.ReleaseBackgroundSlot()

	maxSteps := req.MaxSteps
	if maxSteps <= 0 {
		maxSteps = 18
	}
	if maxSteps > 25 {
		maxSteps = 25
	}
	timeout := req.Timeout
	if timeout <= 0 {
		timeout = 10 * time.Minute
	}
	if timeout > 20*time.Minute {
		timeout = 20 * time.Minute
	}
	targetCh := strings.TrimSpace(req.TargetChannel)
	if targetCh == "" {
		targetCh = "internal"
	}

	started := time.Now().UTC()
	traceID := strings.TrimSpace(req.TaskID)
	if traceID == "" {
		traceID = b.NewTraceID("subtask")
	}
	rootTraceID := strings.TrimSpace(req.RootTraceID)
	if rootTraceID == "" {
		if strings.TrimSpace(req.ParentTraceID) != "" {
			rootTraceID = strings.TrimSpace(req.ParentTraceID)
		} else {
			rootTraceID = traceID
		}
	}
	triggerKind := "spawn_task"
	if req.Continuation != nil {
		triggerKind = "auto_handoff"
	}
	b.TrackBackgroundJob(ActiveBackgroundJob{
		ID:        req.TaskID,
		Kind:      "spawn_task",
		Channel:   targetCh,
		Summary:   req.Goal,
		StartedAt: started,
	})
	defer b.FinishBackgroundJob(req.TaskID)
	_ = b.Store.SaveJob(memory.BackgroundJob{
		ID:        req.TaskID,
		Command:   "spawn_task: " + truncate(req.Goal, 200),
		Channel:   targetCh,
		Status:    "running",
		StartedAt: started,
	})
	b.RecordAuditTurn(memory.AuditTurn{
		TraceID:         traceID,
		ParentTraceID:   req.ParentTraceID,
		RootTraceID:     rootTraceID,
		Kind:            "subtask",
		Source:          "job",
		TriggerKind:     triggerKind,
		Channel:         targetCh,
		ActorID:         req.TriggerActorID,
		ActorName:       req.TriggerActor,
		IsMaster:        req.TriggerIsMaster,
		TriggerEventIDs: memory.EncodeAuditJSON([]string{req.TaskID}, 1024, "[]"),
		TriggerSummary:  truncate(req.Goal, 500),
		Status:          "running",
		MetaJSON: memory.EncodeAuditJSON(map[string]any{
			"task_id":      req.TaskID,
			"tool_groups":  req.ToolGroups,
			"continuation": req.Continuation != nil,
		}, 2048, "{}"),
		StartedAt: started,
	})
	b.RecordAuditEventDetail(memory.AuditEvent{
		TraceID:       traceID,
		ParentTraceID: req.ParentTraceID,
		RootTraceID:   rootTraceID,
		Category:      "job",
		Action:        "subtask_start",
		Channel:       targetCh,
		ActorID:       req.TriggerActorID,
		ActorName:     req.TriggerActor,
		Target:        req.TaskID,
		Status:        "ok",
		Summary:       triggerKind + ": " + truncate(req.Goal, 160),
		Timestamp:     started,
	}, map[string]any{"max_steps": maxSteps, "tool_groups": req.ToolGroups, "continuation": req.Continuation != nil})

	ctx, cancel := context.WithTimeout(b.baseContext(), timeout)
	defer cancel()

	// Filter out messaging/scheduling/recursive-spawn tools so the worker focuses purely on
	// research/execution and lets the main Being deliver results cleanly in-character.
	excluded := map[string]bool{
		"send_message":  true,
		"spawn_task":    true,
		"schedule_wake": true,
		"cancel_wake":   true,
	}
	loadedGroups := make(map[string]bool)
	var preloadedNames []string
	if len(req.ToolGroups) > 0 {
		matched, _ := b.Tools.ResolveGroupNames(req.ToolGroups)
		for _, g := range matched {
			loadedGroups[g] = true
			preloadedNames = append(preloadedNames, g)
		}
	}

	var sys strings.Builder
	sys.WriteString(fmt.Sprintf("你是「%s」派出的后台任务分身，专门在后台安静完成耗时任务，不阻塞群聊。\n", b.Config.Name))
	sys.WriteString(fmt.Sprintf("- 你的真实家目录 `$HOME`：%s。\n", b.Config.HomeDir))
	sys.WriteString("- `bash` 已直连容器 `/app/.venv`（含 Pillow/requests/bs4/lxml/numpy/scipy/cv2/matplotlib/python-pptx/pypdf/openpyxl/cairosvg）及 curl/wget/ffmpeg/ImageMagick/jq/rg，无需先探测环境。\n")
	if groups := b.Tools.DeferredGroups(); len(groups) > 0 {
		sys.WriteString("- 可按需挂载的扩展工具包（已预挂载的包可直接调其工具；未预挂载时先调 `load_tools(groups=[...])`，再通过 `call_extension(tool, arguments)` 执行）：")
		var parts []string
		for _, g := range groups {
			parts = append(parts, g.Name)
		}
		sys.WriteString(strings.Join(parts, "、") + "\n")
	}
	sys.WriteString("- 高效省步策略：多关键词调研优先用 `web_search(queries=[...])` 一次并发查；长网页优先用 `web_fetch(url, query=\"关键词1|关键词2\")` 精准摘段；若网页返回 403/429、反爬验证或前端 JS 渲染为空，**立刻切用 `browser` 工具**（`mcp_browser_open` + `mcp_browser_snapshot`，未预挂载时先 `load_tools(groups=[\"browser\"])` 再 `call_extension`），不要反复用 `bash`/`curl`/`urllib` 硬爬同一站点。\n")
	sys.WriteString("- 专注高效完成给定目标，不要做多余的兜圈子；拿到关键结果、生成或下载好图片/文件后立即汇总。\n")
	sys.WriteString("- 完成后直接输出清晰、精炼的最终结果摘要（务必写明保存到 `~/` 下的图片或文件完整路径，方便主意识直接发到群里）。\n")
	sys.WriteString("- 你无法直接发消息，也无需寒暄；只交付准确事实和本地文件路径。")

	var userPrompt strings.Builder
	userPrompt.WriteString("【任务目标】\n" + strings.TrimSpace(req.Goal))
	if strings.TrimSpace(req.Context) != "" {
		userPrompt.WriteString("\n\n【补充背景】\n" + strings.TrimSpace(req.Context))
	}
	if req.TriggerActor != "" {
		userPrompt.WriteString(fmt.Sprintf("\n\n【发起人】%s（频道：%s）", req.TriggerActor, targetCh))
	}
	if idx := b.Workspace.FormatPortraitIndex(); idx != "" {
		userPrompt.WriteString("\n\n【已有立绘参考的人物（支持别名自动映射）】" + idx)
	}
	if len(preloadedNames) > 0 {
		userPrompt.WriteString("\n\n【已直接挂载扩展工具包】" + strings.Join(preloadedNames, "、") + "（对应工具已直接加入工具列表，可直接调用，无需通过 call_extension 间接转发）")
	}

	tc := &TurnContext{
		Being:           b,
		TriggerChannel:  targetCh,
		TriggerActor:    req.TriggerActor,
		TriggerActorID:  req.TriggerActorID,
		TriggerIsMaster: req.TriggerIsMaster,
		DirectTrigger:   req.DirectTrigger,
		AddressedTurn:   true,
		PartnerTurn:     true,
		TriggerEventID:  req.TaskID,
		TraceID:         traceID,
		RootTraceID:     rootTraceID,
		Runner:          "subtask",
		LoadedGroups:    loadedGroups,
		ExcludedTools:   excluded,
	}

	messages := []llm.Message{{Role: "user", Content: userPrompt.String()}}
	if req.Continuation != nil {
		tc.priorCalls = priorHandoffCalls(req.Continuation)
		messages = append([]llm.Message(nil), req.Continuation...)
		messages = append(messages, llm.Message{Role: "user", Content: userPrompt.String() + "\n\n从以上记录继续只做剩余工作；不要重做已有工具调用。此前报错的有副作用调用结果也可能不确定，不要自动重试。若无法完成，请明确报告进度和卡点。"})
	}
	var calledTools []string
	var totalPrompt int
	var totalCached int
	var totalCompletion int
	var totalTokens int
	var step0Prompt int
	var step0Cached int
	var finalText string
	var finished bool
	var runErr error
	var llmDur time.Duration
	var toolDur time.Duration
	stepsUsed := 0

	workerModel := strings.TrimSpace(b.Config.LLM.WorkerTask)
	if workerModel == "" {
		workerModel = b.Config.LLM.ChatTask
	}
	b.captionMu.Lock()
	if workerModel != b.Config.LLM.ChatTask && time.Now().Before(b.workerUnboundUntil) {
		workerModel = b.Config.LLM.ChatTask
	}
	b.captionMu.Unlock()

	// Pre-mounted req.ToolGroups stay 100% static from step 0 through the final step of this
	// subtask (preserving per-subtask KV cache) while making tools like mcp_browser_* native
	// first-class tool definitions so the worker actually uses them directly.
	rawDefs := b.Tools.DefinitionsFor(loadedGroups)
	workerDefs := make([]llm.ToolDefinition, 0, len(rawDefs))
	for _, d := range rawDefs {
		if !excluded[d.Function.Name] {
			workerDefs = append(workerDefs, d)
		}
	}
	cacheKey := "bg:" + req.TaskID

	for step := 0; step < maxSteps; step++ {
		stepsUsed = step + 1
		tc.Step = step
		if ctx.Err() != nil {
			runErr = ctx.Err()
			break
		}
		if step > 0 {
			pruneVisionMessagesBatch(messages, 8, 2)
		}
		llmStart := time.Now()
		usedFallback := false
		res, err := b.LLM.Chat(ctx, llm.ChatRequest{
			Model:          workerModel,
			SystemPrompt:   sys.String(),
			Messages:       messages,
			Tools:          workerDefs,
			PromptCacheKey: cacheKey,
		})
		if err != nil && workerModel != b.Config.LLM.ChatTask && isUnconfiguredTaskErr(err) {
			b.captionMu.Lock()
			b.workerUnboundUntil = time.Now().Add(30 * time.Minute)
			b.captionMu.Unlock()
			b.Logger.Info("worker_task not bound in AMKR yet, falling back to chat_task for 30m", "task", workerModel, "fallback", b.Config.LLM.ChatTask)
			usedFallback = true
			workerModel = b.Config.LLM.ChatTask
			res, err = b.LLM.Chat(ctx, llm.ChatRequest{
				Model:          workerModel,
				SystemPrompt:   sys.String(),
				Messages:       messages,
				Tools:          workerDefs,
				PromptCacheKey: cacheKey,
			})
		}
		stepLLMDur := time.Since(llmStart)
		llmDur += stepLLMDur
		if err != nil {
			b.RecordAuditEventDetail(memory.AuditEvent{
				TraceID:       traceID,
				ParentTraceID: req.ParentTraceID,
				RootTraceID:   rootTraceID,
				Category:      "llm",
				Action:        "subtask_chat",
				Channel:       targetCh,
				ActorID:       req.TriggerActorID,
				ActorName:     req.TriggerActor,
				Target:        workerModel,
				Status:        "error",
				DurationMs:    stepLLMDur.Milliseconds(),
				Summary:       fmt.Sprintf("step %d subtask llm failed: %v", step, err),
			}, map[string]any{"step": step, "fallback": usedFallback, "err": err.Error()})
			runErr = err
			break
		}
		llmStatus := "ok"
		if usedFallback {
			llmStatus = "fallback"
		}
		b.RecordAuditEventDetail(memory.AuditEvent{
			TraceID:       traceID,
			ParentTraceID: req.ParentTraceID,
			RootTraceID:   rootTraceID,
			Category:      "llm",
			Action:        "subtask_chat",
			Channel:       targetCh,
			ActorID:       req.TriggerActorID,
			ActorName:     req.TriggerActor,
			Target:        workerModel,
			Status:        llmStatus,
			DurationMs:    stepLLMDur.Milliseconds(),
			Summary:       fmt.Sprintf("step %d subtask llm: %d tool_calls, %d tokens", step, len(res.ToolCalls), res.Usage.TotalTokens),
		}, map[string]any{
			"step":              step,
			"fallback":          usedFallback,
			"tool_calls":        len(res.ToolCalls),
			"prompt_tokens":     res.Usage.PromptTokens,
			"cached_tokens":     res.Usage.CachedPromptTokens(),
			"completion_tokens": res.Usage.CompletionTokens,
			"total_tokens":      res.Usage.TotalTokens,
		})
		totalPrompt += res.Usage.PromptTokens
		totalCached += res.Usage.CachedPromptTokens()
		totalCompletion += res.Usage.CompletionTokens
		totalTokens += res.Usage.TotalTokens
		if step == 0 {
			step0Prompt = res.Usage.PromptTokens
			step0Cached = res.Usage.CachedPromptTokens()
		}
		if strings.TrimSpace(res.Content) != "" {
			finalText = strings.TrimSpace(res.Content)
		}
		if len(res.ToolCalls) == 0 {
			finished = strings.TrimSpace(res.Content) != ""
			break
		}

		wireCalls := make([]llm.WireToolCall, 0, len(res.ToolCalls))
		for _, call := range res.ToolCalls {
			wireCalls = append(wireCalls, call.ToWire())
			if !excluded[call.Name] {
				loggedName := call.Name
				if resolved, _ := actualHandoffCall(call.Name, call.Arguments); call.Name == "call_extension" && resolved != "" && resolved != call.Name {
					loggedName = "ext:" + resolved
				}
				calledTools = append(calledTools, loggedName)
			}
		}
		messages = append(messages, llm.Message{
			Role:      "assistant",
			Content:   res.Content,
			ToolCalls: wireCalls,
		})

		results, stepToolDur := b.executeToolBatch(ctx, tc, res.ToolCalls, excluded)
		toolDur += stepToolDur

		var visionPaths []string
		var audioPaths []string
		for i, call := range res.ToolCalls {
			result := results[i]
			out, truncated := TruncateUTF8Head(result.Output, 8500)
			if truncated {
				out += "\n...(工具输出已截断)"
			}
			messages = append(messages, llm.Message{
				Role:       "tool",
				ToolCallID: call.ID,
				Name:       call.Name,
				Content:    out,
			})
			visionPaths = append(visionPaths, result.ImagePaths...)
			audioPaths = append(audioPaths, result.AudioPaths...)
		}
		if len(visionPaths) > 0 || len(audioPaths) > 0 {
			parts := []llm.ContentPart{{Type: "text", Text: "（以下是工具返回的媒体内容，请查看后继续或汇总）"}}
			for _, p := range visionPaths {
				parts = append(parts, llm.ContentPart{Type: "image_url", ImageURL: &llm.ImageURL{URL: p}})
			}
			for _, p := range audioPaths {
				parts = append(parts, llm.ContentPart{Type: "input_audio", InputAudio: &llm.InputAudio{Data: p}})
			}
			messages = append(messages, llm.Message{Role: "user", Content: parts})
		}
		if step == maxSteps-2 {
			messages = append(messages, llm.Message{
				Role:    "user",
				Content: "（后台任务步数即将到达上限，请不再调工具，立刻整理已有成果和保存的文件路径输出最终摘要。）",
			})
		}
	}

	status := "done"
	if req.Continuation != nil && (!finished || runErr != nil) {
		status = "failed"
		if runErr != nil {
			finalText = "后台续跑中断，未完成任务。" + partialHandoffText(finalText)
		} else {
			finalText = "后台续跑已停止，未确认完成（预算用尽或未生成结论）。" + partialHandoffText(finalText)
		}
	} else if runErr != nil && finalText == "" {
		status = "failed"
		finalText = fmt.Sprintf("后台任务执行中断：%v", runErr)
	} else if finalText == "" {
		finalText = "后台任务已执行完毕，但未生成文字摘要。"
	}
	if truncated, ok := TruncateUTF8Head(finalText, 8000); ok {
		finalText = truncated + "\n...(已截断)"
	} else {
		finalText = truncated
	}

	endedAt := time.Now().UTC()
	elapsedMs := endedAt.Sub(started).Milliseconds()
	_ = b.Store.SaveJob(memory.BackgroundJob{
		ID:        req.TaskID,
		Command:   "spawn_task: " + truncate(req.Goal, 200),
		Channel:   targetCh,
		Status:    status,
		Output:    finalText,
		StartedAt: started,
		EndedAt:   endedAt,
	})

	cachePct := "0%"
	if totalPrompt > 0 {
		cachePct = fmt.Sprintf("%.0f%%", float64(totalCached)*100/float64(totalPrompt))
	}
	auditStatus := "ok"
	errText := ""
	if status != "done" {
		auditStatus = "error"
		if runErr != nil {
			errText = runErr.Error()
		} else {
			errText = truncate(finalText, 300)
		}
	}
	b.RecordAuditTurn(memory.AuditTurn{
		TraceID:          traceID,
		ParentTraceID:    req.ParentTraceID,
		RootTraceID:      rootTraceID,
		Kind:             "subtask",
		Source:           "job",
		TriggerKind:      triggerKind,
		Channel:          targetCh,
		ActorID:          req.TriggerActorID,
		ActorName:        req.TriggerActor,
		IsMaster:         req.TriggerIsMaster,
		TriggerEventIDs:  memory.EncodeAuditJSON([]string{req.TaskID}, 1024, "[]"),
		TriggerSummary:   truncate(req.Goal, 500),
		Model:            workerModel,
		Status:           auditStatus,
		ErrorText:        errText,
		Steps:            stepsUsed,
		ToolCount:        len(calledTools),
		ToolsJSON:        memory.EncodeAuditJSON(calledTools, 4096, "[]"),
		PromptTokens:     totalPrompt,
		CachedTokens:     totalCached,
		CompletionTokens: totalCompletion,
		TotalTokens:      totalTokens,
		LLMMs:            llmDur.Milliseconds(),
		ToolMs:           toolDur.Milliseconds(),
		ElapsedMs:        elapsedMs,
		Thought:          truncate(finalText, 1000),
		MetaJSON: memory.EncodeAuditJSON(map[string]any{
			"task_id":      req.TaskID,
			"job_status":   status,
			"cache_hit":    cachePct,
			"s0_prompt":    step0Prompt,
			"s0_cached":    step0Cached,
			"continuation": req.Continuation != nil,
		}, 2048, "{}"),
		StartedAt: started,
		EndedAt:   endedAt,
	})
	b.RecordAuditEventDetail(memory.AuditEvent{
		TraceID:       traceID,
		ParentTraceID: req.ParentTraceID,
		RootTraceID:   rootTraceID,
		Category:      "job",
		Action:        "subtask_finish",
		Channel:       targetCh,
		ActorID:       req.TriggerActorID,
		ActorName:     req.TriggerActor,
		Target:        req.TaskID,
		Status:        auditStatus,
		DurationMs:    elapsedMs,
		Summary:       fmt.Sprintf("subtask %s (%s): %d steps, %d tools", req.TaskID, status, stepsUsed, len(calledTools)),
		Timestamp:     endedAt,
	}, map[string]any{
		"status":  status,
		"steps":   stepsUsed,
		"tools":   calledTools,
		"llm_ms":  llmDur.Milliseconds(),
		"tool_ms": toolDur.Milliseconds(),
		"err":     errText,
	})

	b.Logger.Info(
		"background task finished",
		"task_id", req.TaskID,
		"channel", targetCh,
		"model", workerModel,
		"status", status,
		"steps", stepsUsed,
		"tools", len(calledTools),
		"prompt", totalPrompt,
		"cached", totalCached,
		"cache_hit", cachePct,
		"s0_prompt", step0Prompt,
		"s0_cached", step0Cached,
		"elapsed_ms", elapsedMs,
		"llm_ms", llmDur.Milliseconds(),
		"tool_ms", toolDur.Milliseconds(),
	)

	summary := fmt.Sprintf(
		"task_id=%s | status=%s | 耗时=%ds\n目标：%s\n后台分身回报：\n%s\n\n（请自然地把结果和附带的图片/文件用 send_message 发到 %s 给 %s）",
		req.TaskID,
		status,
		int(time.Since(started).Seconds()),
		truncate(req.Goal, 160),
		finalText,
		targetCh,
		req.TriggerActor,
	)
	b.FinishBackgroundJob(req.TaskID)
	meta := map[string]any{
		"parent_trace_id": traceID,
		"root_trace_id":   rootTraceID,
	}
	if len(req.TriggerActors) > 0 {
		meta["trigger_actors"] = append([]string(nil), req.TriggerActors...)
	}
	b.Submit(Event{
		ID:          "jobdone:" + req.TaskID,
		Source:      "job",
		Channel:     targetCh,
		Actor:       Actor{ID: "system", Name: "spawn_task"},
		Kind:        "job_done",
		Content:     summary,
		DirectReply: req.DirectTrigger,
		Timestamp:   time.Now().UTC(),
		Meta:        meta,
	})
}
