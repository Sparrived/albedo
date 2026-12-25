package tools

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"time"

	"github.com/Sparrived/albedo/internal/channel"
	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

// ---------------------------------------------------------------------------
// web_fetch
// ---------------------------------------------------------------------------

type webFetchTool struct{}

func (t *webFetchTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "web_fetch",
			Description: "抓取一个网页或 API 的文本内容（自动去除脚本/导航/页脚等噪声，适合读文章、看文档、查 JSON）。长页面可传 query 仅提取包含目标关键词的相关段落，大幅节省上下文。",
			Parameters: schema(map[string]any{
				"url":       map[string]any{"type": "string", "description": "http:// 或 https:// 地址"},
				"query":     map[string]any{"type": "string", "description": "可选：只提取包含这些关键词的段落及相邻上下文（支持用 | 传多个关键词，OR 匹配）"},
				"max_chars": map[string]any{"type": "integer", "description": "最大返回字符数（默认 8000，后台任务默认 6000，最大 20000）"},
			}, "url"),
		},
	}
}

var (
	scriptStyleRe = regexp.MustCompile(`(?is)<(script|style|noscript|svg)[^>]*>.*?</(script|style|noscript|svg)>`)
	boilerplateRe = regexp.MustCompile(`(?is)<(nav|header|footer|aside)[^>]*>.*?</(nav|header|footer|aside)>`)
	htmlTagRe     = regexp.MustCompile(`<[^>]+>`)
	multiSpaceRe  = regexp.MustCompile(`[ \t]+`)
	multiNewline  = regexp.MustCompile(`\n{3,}`)
	githubRepoRe  = regexp.MustCompile(`^https?://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/?$`)
)

func (t *webFetchTool) Execute(ctx context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		URL      string `json:"url"`
		Query    string `json:"query"`
		MaxChars int    `json:"max_chars"`
	}
	if err := json.Unmarshal(raw, &args); err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	u := strings.TrimSpace(args.URL)
	if !strings.HasPrefix(u, "http://") && !strings.HasPrefix(u, "https://") {
		return core.ToolResult{Output: "仅支持 http:// 或 https:// URL", IsError: true}
	}
	defaultLimit := 8000
	if tc != nil && tc.Runner == "subtask" {
		defaultLimit = 6000
	}
	limit := args.MaxChars
	if limit <= 0 {
		limit = defaultLimit
	}
	if limit > 20000 {
		limit = 20000
	}

	// Fast-path for GitHub repository root URLs: fetch compact API metadata + raw README concurrently
	// instead of downloading and regex-stripping a heavy 500KB HTML page.
	if m := githubRepoRe.FindStringSubmatch(u); len(m) == 3 {
		if out, ok := fetchGitHubRepoFast(ctx, m[1], strings.TrimSuffix(m[2], ".git"), limit); ok {
			if q := strings.TrimSpace(args.Query); q != "" {
				if filtered := filterFetchedParagraphs(out, q); filtered != "" {
					out = filtered
				}
			}
			return core.ToolResult{Output: out}
		}
	}

	reqCtx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(reqCtx, http.MethodGet, u, nil)
	if err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	req.Header.Set("User-Agent", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
	req.Header.Set("Accept-Language", "zh-CN,zh;q=0.9,en;q=0.8")
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return core.ToolResult{Output: "请求失败: " + err.Error(), IsError: true}
	}
	defer resp.Body.Close()

	bodyBytes, err := io.ReadAll(io.LimitReader(resp.Body, 512*1024))
	if err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	rawText := string(bodyBytes)
	text := rawText
	ct := strings.ToLower(resp.Header.Get("Content-Type"))
	isHTML := strings.Contains(ct, "text/html") || strings.Contains(strings.ToLower(rawText[:min(len(rawText), 256)]), "<html")
	if isHTML {
		cleaned := scriptStyleRe.ReplaceAllString(rawText, " ")
		trimmed := boilerplateRe.ReplaceAllString(cleaned, "\n")
		// Keep boilerplate-stripped version only if it still leaves meaningful content.
		plainTrimmed := cleanHTMLToText(trimmed)
		if len([]rune(plainTrimmed)) >= 120 {
			text = plainTrimmed
		} else {
			text = cleanHTMLToText(cleaned)
		}
	}

	if q := strings.TrimSpace(args.Query); q != "" {
		if filtered := filterFetchedParagraphs(text, q); filtered != "" {
			text = filtered
		} else {
			text = fmt.Sprintf("（页面中未找到包含 %q 的段落；以下为开头预览）\n%s", q, text)
		}
	}
	if r := []rune(text); len(r) > limit {
		text = string(r[:limit]) + "\n...(内容过长已截断；可用 query 参数按关键词精准提取)"
	}
	out := fmt.Sprintf("HTTP %d\n%s", resp.StatusCode, text)
	if hint := browserFallbackHint(tc, resp.StatusCode, isHTML, len(bodyBytes), rawText, text); hint != "" {
		out += "\n\n" + hint
	}
	return core.ToolResult{Output: out}
}

func cleanHTMLToText(s string) string {
	s = htmlTagRe.ReplaceAllString(s, "\n")
	s = multiSpaceRe.ReplaceAllString(s, " ")
	s = multiNewline.ReplaceAllString(s, "\n\n")
	return strings.TrimSpace(s)
}

func filterFetchedParagraphs(text, rawQuery string) string {
	terms, explicitMulti := splitMemoryQueryTerms(rawQuery)
	if !explicitMulti {
		if fields := splitWhitespaceTerms(rawQuery); len(fields) > 1 {
			// Match either the whole phrase or any token.
			terms = append([]string{strings.TrimSpace(rawQuery)}, fields...)
		}
	}
	lowerTerms := make([]string, 0, len(terms))
	for _, t := range terms {
		if lt := strings.ToLower(strings.TrimSpace(t)); lt != "" {
			lowerTerms = append(lowerTerms, lt)
		}
	}
	if len(lowerTerms) == 0 {
		return ""
	}
	paras := strings.Split(text, "\n\n")
	if len(paras) <= 1 {
		paras = strings.Split(text, "\n")
	}
	include := make([]bool, len(paras))
	hitCount := 0
	for i, p := range paras {
		lp := strings.ToLower(p)
		for _, lt := range lowerTerms {
			if strings.Contains(lp, lt) {
				include[i] = true
				if i > 0 {
					include[i-1] = true
				}
				if i+1 < len(paras) {
					include[i+1] = true
				}
				hitCount++
				break
			}
		}
	}
	if hitCount == 0 {
		return ""
	}
	var kept []string
	prevIncluded := false
	for i, p := range paras {
		p = strings.TrimSpace(p)
		if p == "" {
			continue
		}
		if include[i] {
			if len(kept) > 0 && !prevIncluded {
				kept = append(kept, "---")
			}
			kept = append(kept, p)
			prevIncluded = true
		} else {
			prevIncluded = false
		}
	}
	return strings.Join(kept, "\n\n")
}

func browserFallbackHint(tc *core.TurnContext, statusCode int, isHTML bool, rawBytes int, rawText, plainText string) string {
	if tc == nil || tc.Being == nil || tc.Being.Tools == nil {
		return ""
	}
	if len(tc.Being.Tools.GroupToolNames("browser")) == 0 {
		return ""
	}
	blocked := statusCode == http.StatusUnauthorized ||
		statusCode == http.StatusForbidden ||
		statusCode == http.StatusTooManyRequests ||
		statusCode == http.StatusServiceUnavailable
	if !blocked && isHTML {
		sample := strings.ToLower(rawText[:min(len(rawText), 4096)])
		for _, marker := range []string{
			"just a moment",
			"attention required",
			"cf-browser-verification",
			"cloudflare",
			"enable javascript",
			"please turn javascript on",
			"access denied",
		} {
			if strings.Contains(sample, marker) {
				blocked = true
				break
			}
		}
		if !blocked && rawBytes > 4096 && len([]rune(plainText)) < 120 {
			blocked = true
		}
	}
	if !blocked {
		return ""
	}
	if tc.LoadedGroups != nil && tc.LoadedGroups["browser"] {
		return "[浏览器兜底提示] 该页面疑似触发反爬/限流或依赖前端渲染，请勿反复用 bash/curl/urllib 硬爬，直接调用 mcp_browser_open 和 mcp_browser_snapshot 用浏览器打开读取。"
	}
	return "[浏览器兜底提示] 该页面疑似触发反爬/限流或依赖前端渲染，请勿反复用 bash/curl/urllib 硬爬，可先调用 load_tools(groups=[\"browser\"])，再通过 call_extension 调 mcp_browser_open / mcp_browser_snapshot 打开读取。"
}

func fetchGitHubRepoFast(ctx context.Context, owner, repo string, limit int) (string, bool) {
	reqCtx, cancel := context.WithTimeout(ctx, 8*time.Second)
	defer cancel()

	var metaSummary string
	var readmeText string
	var wg sync.WaitGroup
	wg.Add(2)
	go func() {
		defer wg.Done()
		req, err := http.NewRequestWithContext(reqCtx, http.MethodGet, fmt.Sprintf("https://api.github.com/repos/%s/%s", owner, repo), nil)
		if err != nil {
			return
		}
		req.Header.Set("User-Agent", "Albedo/1.0")
		req.Header.Set("Accept", "application/vnd.github+json")
		resp, err := http.DefaultClient.Do(req)
		if err != nil || resp.StatusCode >= 400 {
			if resp != nil {
				resp.Body.Close()
			}
			return
		}
		defer resp.Body.Close()
		var meta struct {
			FullName    string   `json:"full_name"`
			Description string   `json:"description"`
			Language    string   `json:"language"`
			Stars       int      `json:"stargazers_count"`
			Topics      []string `json:"topics"`
			PushedAt    string   `json:"pushed_at"`
		}
		if json.NewDecoder(io.LimitReader(resp.Body, 128*1024)).Decode(&meta) == nil && meta.FullName != "" {
			metaSummary = fmt.Sprintf("GitHub Repo: %s | Stars: %d | Language: %s | Updated: %s\nDescription: %s",
				meta.FullName, meta.Stars, meta.Language, meta.PushedAt, meta.Description)
			if len(meta.Topics) > 0 {
				metaSummary += "\nTopics: " + strings.Join(meta.Topics, ", ")
			}
		}
	}()
	go func() {
		defer wg.Done()
		for _, fname := range []string{"README.md", "readme.md"} {
			req, err := http.NewRequestWithContext(reqCtx, http.MethodGet, fmt.Sprintf("https://raw.githubusercontent.com/%s/%s/HEAD/%s", owner, repo, fname), nil)
			if err != nil {
				continue
			}
			req.Header.Set("User-Agent", "Albedo/1.0")
			resp, err := http.DefaultClient.Do(req)
			if err != nil {
				continue
			}
			raw, rerr := io.ReadAll(io.LimitReader(resp.Body, 256*1024))
			resp.Body.Close()
			if resp.StatusCode == http.StatusOK && rerr == nil && len(raw) > 0 {
				readmeText = strings.TrimSpace(string(raw))
				return
			}
		}
	}()
	wg.Wait()

	if metaSummary == "" && readmeText == "" {
		return "", false
	}
	var out strings.Builder
	out.WriteString("HTTP 200 (GitHub Fast-Path)\n")
	if metaSummary != "" {
		out.WriteString(metaSummary)
		out.WriteString("\n\n")
	}
	if readmeText != "" {
		out.WriteString("## README\n")
		out.WriteString(readmeText)
	}
	text := out.String()
	if r := []rune(text); len(r) > limit {
		text = string(r[:limit]) + "\n...(内容过长已截断)"
	}
	return text, true
}

// ---------------------------------------------------------------------------
// read_image
// ---------------------------------------------------------------------------

type readImageTool struct{}

func (t *readImageTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "read_image",
			Description: "把你家目录、立绘库或缓存中的一张或多张本地图片读进视觉通道直接查看（支持 path 单张或 paths 批量一次读最多 6 张）。",
			Parameters: schema(map[string]any{
				"path":  map[string]any{"type": "string", "description": "单张本地图片路径（支持 ~/ 开头，与 paths 二选一）"},
				"paths": map[string]any{"type": "array", "items": map[string]any{"type": "string"}, "description": "可选：批量一次查看的多张本地图片路径（最多 6 张）"},
			}),
		},
	}
}

func (t *readImageTool) Execute(_ context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Path  string   `json:"path"`
		Paths []string `json:"paths"`
	}
	if err := json.Unmarshal(raw, &args); err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	var rawPaths []string
	if p := strings.TrimSpace(args.Path); p != "" {
		rawPaths = append(rawPaths, p)
	}
	for _, p := range args.Paths {
		if p = strings.TrimSpace(p); p != "" {
			rawPaths = append(rawPaths, p)
		}
	}
	if len(rawPaths) == 0 {
		return core.ToolResult{Output: "path 或 paths 不能为空", IsError: true}
	}
	if len(rawPaths) > 6 {
		rawPaths = rawPaths[:6]
	}
	var resolved []string
	var errs []string
	for _, p := range rawPaths {
		rp, err := resolveReadableMediaPath(tc.Being, p)
		if err != nil {
			errs = append(errs, err.Error())
			continue
		}
		resolved = append(resolved, rp)
	}
	if len(resolved) == 0 {
		return core.ToolResult{Output: strings.Join(errs, "; "), IsError: true}
	}
	var gifNotes []string
	for _, rp := range resolved {
		meta := llm.InspectImageFile(rp)
		if meta.MIME == "image/gif" {
			summary := llm.FormatGIFSummary(meta.Frames, meta.DurationMs, meta.Width, meta.Height)
			if meta.Animated {
				gifNotes = append(gifNotes, fmt.Sprintf("%s 实际为 GIF 动图（%s）", filepath.Base(rp), summary))
			} else {
				gifNotes = append(gifNotes, fmt.Sprintf("%s 实际为单帧 GIF（%s）", filepath.Base(rp), summary))
			}
		}
	}
	out := "已加载图片到视觉通道: " + strings.Join(resolved, ", ")
	if len(gifNotes) > 0 {
		out += "\n（动图提示：" + strings.Join(gifNotes, "；") + "）"
	}
	if len(errs) > 0 {
		out += "（部分跳过：" + strings.Join(errs, "; ") + "）"
	}
	return core.ToolResult{
		Output:     out,
		ImagePaths: resolved,
	}
}

func resolveReadableMediaPath(b *core.Being, raw string) (string, error) {
	p := strings.TrimSpace(raw)
	if p == "" {
		return "", fmt.Errorf("图片路径不能为空")
	}
	if strings.HasPrefix(p, "~/") || strings.HasPrefix(p, `~\`) {
		p = filepath.Join(b.Config.HomeDir, p[2:])
	} else if !filepath.IsAbs(p) {
		p = filepath.Join(b.Config.HomeDir, p)
	}
	absTarget, err := filepath.Abs(p)
	if err != nil {
		return "", err
	}
	allowedRoots := []string{
		b.Config.HomeDir,
		filepath.Join(b.Config.DataDir, "assets"),
		filepath.Join(b.Config.DataDir, "media_cache"),
		os.TempDir(),
	}
	ok := false
	for _, root := range allowedRoots {
		if strings.TrimSpace(root) == "" {
			continue
		}
		absRoot, _ := filepath.Abs(root)
		if absTarget == absRoot || strings.HasPrefix(absTarget, absRoot+string(filepath.Separator)) {
			ok = true
			break
		}
	}
	if !ok {
		return "", fmt.Errorf("图片路径 %q 不在允许目录（$HOME / assets / media_cache / /tmp）内", raw)
	}
	if _, err := os.Stat(absTarget); err != nil {
		return "", fmt.Errorf("图片不存在: %s", raw)
	}
	return absTarget, nil
}

// ---------------------------------------------------------------------------
// generate_image
// ---------------------------------------------------------------------------

type generateImageTool struct{}

func (t *generateImageTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "generate_image",
			Description: "调用生图模型画一张图（可自动按人物名附带立绘参考图以保持外貌一致，也可手传参考图），保存到 ~/generated/。支持 async=true 在后台异步画图（不阻塞群聊），若同时提供 caption 可画完直发省去额外等待。",
			Parameters: schema(map[string]any{
				"prompt":           map[string]any{"type": "string", "description": "生图描述词"},
				"characters":       map[string]any{"type": "array", "items": map[string]any{"type": "string"}, "description": "可选：画中出现的人物名列表（如 [\"月白\"] 或 [\"月白\", \"临雀\"]），会自动附带立绘库里对应的参考图保持画风与长相一致"},
				"reference_images": map[string]any{"type": "array", "items": map[string]any{"type": "string"}, "description": "可选：额外参考图本地路径列表"},
				"quality":          map[string]any{"type": "string", "description": "可选：清晰度/精细度档位（如 low、medium、high、auto；对方要求高清/精细细节时可传 high，留空走默认）"},
				"size":             map[string]any{"type": "string", "description": "可选：输出分辨率或画幅（如 auto、1024x1024、1536x1024 横屏、1024x1536 竖屏；若上游模型支持也可传 2K、4K 等；留空走默认，不兼容会自动回退默认）"},
				"async":            map[string]any{"type": "boolean", "description": "推荐设为 true：在后台异步生图并立刻释放聊天主循环，画图期间可继续正常陪群友聊天"},
				"deliver_to":       map[string]any{"type": "string", "description": "可选：画完后直接发送到的目标通道（如 qq:group:xxx；留空则默认当前触发频道）"},
				"caption":          map[string]any{"type": "string", "description": "可选：画完后随图一起发出的配文。填写后将直接发图，省掉画完再回头思考发图的一轮耗时"},
			}, "prompt"),
		},
	}
}

func (t *generateImageTool) Execute(ctx context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Prompt          string   `json:"prompt"`
		Characters      []string `json:"characters"`
		ReferenceImages []string `json:"reference_images"`
		Quality         string   `json:"quality"`
		Size            string   `json:"size"`
		Async           bool     `json:"async"`
		DeliverTo       string   `json:"deliver_to"`
		Caption         string   `json:"caption"`
	}
	if err := json.Unmarshal(raw, &args); err != nil || strings.TrimSpace(args.Prompt) == "" {
		return core.ToolResult{Output: "prompt 不能为空", IsError: true}
	}
	seenRef := make(map[string]bool)
	seenCanon := make(map[string]bool)
	var refs []string
	var matchedChars []string
	var unmatchedChars []string
	if len(args.Characters) > 0 && tc.Being.Workspace != nil {
		for _, ch := range args.Characters {
			ch = strings.TrimSpace(ch)
			if ch == "" {
				continue
			}
			canon, paths, viaAlias, ok := tc.Being.Workspace.ResolvePortrait(ch)
			if !ok || len(paths) == 0 {
				unmatchedChars = append(unmatchedChars, ch)
				continue
			}
			if !seenCanon[canon] {
				seenCanon[canon] = true
				if viaAlias {
					matchedChars = append(matchedChars, fmt.Sprintf("%s->%s", ch, canon))
				} else {
					matchedChars = append(matchedChars, canon)
				}
			}
			limit := len(paths)
			if limit > 2 {
				limit = 2
			}
			for _, p := range paths[:limit] {
				if !seenRef[p] {
					seenRef[p] = true
					refs = append(refs, p)
				}
			}
		}
	}
	var gifRefNotes []string
	for _, p := range args.ReferenceImages {
		rp, err := resolveReadableMediaPath(tc.Being, p)
		if err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		if meta := llm.InspectImageFile(rp); meta.MIME == "image/gif" && meta.Animated {
			gifRefNotes = append(gifRefNotes, fmt.Sprintf("%s(%s)", filepath.Base(rp), llm.FormatGIFSummary(meta.Frames, meta.DurationMs, meta.Width, meta.Height)))
		}
		if !seenRef[rp] {
			seenRef[rp] = true
			refs = append(refs, rp)
		}
	}
	task := tc.Being.Config.LLM.ImageTask
	if task == "" {
		task = "image_generate"
	}
	deliverTo := strings.TrimSpace(args.DeliverTo)
	if deliverTo == "" && strings.TrimSpace(args.Caption) != "" {
		deliverTo = tc.TriggerChannel
	}
	caption := strings.TrimSpace(args.Caption)

	// Async background image generation: immediately releases the single-writer chat loop!
	if args.Async {
		if !tc.Being.AcquireBackgroundSlot() {
			return core.ToolResult{Output: "后台并发任务已满，请稍后再试或先同步生成", IsError: true}
		}
		being := tc.Being
		targetCh := deliverTo
		if targetCh == "" {
			targetCh = tc.TriggerChannel
		}
		if targetCh == "" {
			targetCh = "internal"
		}
		directTrigger := tc.DirectTrigger && targetCh == tc.TriggerChannel
		triggerActor := tc.TriggerActor
		triggerActorID := tc.TriggerActorID
		botOnlyTurn := tc.BotOnlyTurn
		addressedTurn := tc.AddressedTurn
		partnerTurn := tc.PartnerTurn
		triggerActors := append([]string(nil), tc.TriggerActors...)
		promptText := args.Prompt
		sizeStr := strings.TrimSpace(args.Size)
		qualityStr := strings.TrimSpace(args.Quality)
		jobID := fmt.Sprintf("imgjob-%d", time.Now().UnixNano())
		autoSend := caption != "" && targetCh != "" && targetCh != "internal"
		parentTraceID := tc.TraceID
		rootTraceID := tc.RootTraceID
		if rootTraceID == "" {
			rootTraceID = parentTraceID
		}
		if rootTraceID == "" {
			rootTraceID = jobID
		}
		started := time.Now().UTC()
		_ = being.Store.SaveJob(memory.BackgroundJob{
			ID:        jobID,
			Command:   "generate_image: " + memory.SanitizeAuditText(promptText, 200),
			Channel:   targetCh,
			Status:    "running",
			StartedAt: started,
		})
		being.RecordAuditEventDetail(memory.AuditEvent{
			TraceID:       jobID,
			ParentTraceID: parentTraceID,
			RootTraceID:   rootTraceID,
			Category:      "job",
			Action:        "image_job_start",
			Channel:       targetCh,
			ActorID:       triggerActorID,
			ActorName:     triggerActor,
			Target:        jobID,
			Status:        "ok",
			Summary:       memory.SanitizeAuditText(promptText, 200),
			Timestamp:     started,
		}, map[string]any{"task": task, "size": sizeStr, "quality": qualityStr, "auto_send": autoSend, "refs": len(refs)})
		being.TrackBackgroundJob(core.ActiveBackgroundJob{
			ID:        jobID,
			Kind:      "generate_image",
			Channel:   targetCh,
			Summary:   promptText,
			AutoSend:  autoSend,
			StartedAt: started,
		})

		go func() {
			defer being.ReleaseBackgroundSlot()
			defer being.FinishBackgroundJob(jobID)
			asyncTimeout := time.Duration(being.Config.LLM.ImageTimeoutSeconds)*time.Second + 2*time.Minute
			if asyncTimeout < 5*time.Minute {
				asyncTimeout = 5 * time.Minute
			}
			runCtx, cancel := context.WithTimeout(context.Background(), asyncTimeout)
			defer cancel()
			outPath, note, err := runGenerateAndSave(runCtx, being, jobID, rootTraceID, targetCh, task, promptText, sizeStr, qualityStr, refs, matchedChars)
			endedAt := time.Now().UTC()
			meta := map[string]any{
				"parent_trace_id": jobID,
				"root_trace_id":   rootTraceID,
			}
			if len(triggerActors) > 0 {
				meta["trigger_actors"] = triggerActors
			}
			if err != nil {
				_ = being.Store.SaveJob(memory.BackgroundJob{
					ID:        jobID,
					Command:   "generate_image: " + memory.SanitizeAuditText(promptText, 200),
					Channel:   targetCh,
					Status:    "failed",
					Output:    err.Error(),
					StartedAt: started,
					EndedAt:   endedAt,
				})
				being.RecordAuditEventDetail(memory.AuditEvent{
					TraceID:       jobID,
					ParentTraceID: parentTraceID,
					RootTraceID:   rootTraceID,
					Category:      "job",
					Action:        "image_job_finish",
					Channel:       targetCh,
					ActorID:       triggerActorID,
					ActorName:     triggerActor,
					Target:        jobID,
					Status:        "error",
					DurationMs:    endedAt.Sub(started).Milliseconds(),
					Summary:       "async image generation failed: " + err.Error(),
					Timestamp:     endedAt,
				}, map[string]any{"err": err.Error()})
				being.FinishBackgroundJob(jobID)
				being.Submit(core.Event{
					ID:          "jobdone:" + jobID,
					Source:      "job",
					Channel:     targetCh,
					Actor:       core.Actor{ID: "system", Name: "generate_image"},
					Kind:        "job_done",
					Content:     fmt.Sprintf("后台生图失败：%v\n原提示词：%s\n请顺口告诉 %s 这次画图失败了或换个思路重试。", err, promptText, triggerActor),
					DirectReply: directTrigger,
					Timestamp:   endedAt,
					Meta:        meta,
				})
				return
			}
			_ = being.Store.SaveJob(memory.BackgroundJob{
				ID:        jobID,
				Command:   "generate_image: " + memory.SanitizeAuditText(promptText, 200),
				Channel:   targetCh,
				Status:    "done",
				Output:    note,
				StartedAt: started,
				EndedAt:   endedAt,
			})
			deliveredDirectly := false
			if autoSend {
				if derr := deliverGeneratedImage(runCtx, being, targetCh, directTrigger, botOnlyTurn, addressedTurn, partnerTurn, triggerActors, outPath, caption); derr == nil {
					deliveredDirectly = true
					being.Logger.Info("async generated image delivered directly", "channel", targetCh, "path", outPath)
				}
			}
			being.RecordAuditEventDetail(memory.AuditEvent{
				TraceID:       jobID,
				ParentTraceID: parentTraceID,
				RootTraceID:   rootTraceID,
				Category:      "job",
				Action:        "image_job_finish",
				Channel:       targetCh,
				ActorID:       triggerActorID,
				ActorName:     triggerActor,
				Target:        jobID,
				Status:        "ok",
				DurationMs:    endedAt.Sub(started).Milliseconds(),
				Summary:       note,
				Timestamp:     endedAt,
			}, map[string]any{"path": outPath, "delivered_directly": deliveredDirectly})
			if deliveredDirectly {
				return
			}
			being.FinishBackgroundJob(jobID)
			being.Submit(core.Event{
				ID:          "jobdone:" + jobID,
				Source:      "job",
				Channel:     targetCh,
				Actor:       core.Actor{ID: "system", Name: "generate_image"},
				Kind:        "job_done",
				Content:     fmt.Sprintf("后台画好图啦！%s\n请用 send_message(channel=%q, images=[%q], text=...) 发到频道里给 %s 看！", note, targetCh, outPath, triggerActor),
				DirectReply: directTrigger,
				Timestamp:   time.Now().UTC(),
				Meta:        meta,
			})
		}()

		msg := fmt.Sprintf("已转入后台异步生图（%s），画图期间主聊天循环已释放，可以继续陪群里聊天。", jobID)
		if len(matchedChars) > 0 {
			msg += fmt.Sprintf("已挂载人物立绘：%s。", strings.Join(matchedChars, "、"))
		}
		if len(unmatchedChars) > 0 {
			msg += fmt.Sprintf("未在立绘库匹配到：%s。", strings.Join(unmatchedChars, "、"))
		}
		if len(gifRefNotes) > 0 {
			msg += fmt.Sprintf("注：参考图 %s 为 GIF 动图，本次生图已自动取首帧作静态参考；若需保留动画请再合成循环 GIF。", strings.Join(gifRefNotes, "、"))
		}
		if caption != "" && targetCh != "" && targetCh != "internal" {
			msg += "画完后会自动配文直发，无需额外等待。"
		} else {
			msg += "画完后会自动通知你把图发出去。"
		}
		return core.ToolResult{
			Output:  msg,
			EndTurn: tc.SentCount > 0 || caption != "",
		}
	}

	outPath, note, err := runGenerateAndSave(ctx, tc.Being, tc.TraceID, tc.RootTraceID, tc.TriggerChannel, task, args.Prompt, strings.TrimSpace(args.Size), strings.TrimSpace(args.Quality), refs, matchedChars)
	if err != nil {
		return core.ToolResult{Output: "生图失败: " + err.Error(), IsError: true}
	}
	if len(unmatchedChars) > 0 {
		note += fmt.Sprintf("（未在立绘库匹配到：%s）", strings.Join(unmatchedChars, "、"))
	}
	if len(gifRefNotes) > 0 {
		note += fmt.Sprintf("（注：参考图 %s 为 GIF 动图，本次生图已自动取首帧作静态参考）", strings.Join(gifRefNotes, "、"))
	}
	if caption != "" && deliverTo != "" && deliverTo != "internal" {
		if derr := deliverGeneratedImage(ctx, tc.Being, deliverTo, tc.DirectTrigger, tc.BotOnlyTurn, tc.AddressedTurn, tc.PartnerTurn, tc.TriggerActors, outPath, caption); derr == nil {
			tc.SentCount++
			return core.ToolResult{
				Output:  note + "，已直接发送到 " + deliverTo,
				EndTurn: true,
			}
		}
	}
	return core.ToolResult{
		Output:     note,
		ImagePaths: []string{outPath},
	}
}

func runGenerateAndSave(ctx context.Context, being *core.Being, traceID, rootTraceID, channelID, task, prompt, size, quality string, refs, matchedChars []string) (string, string, error) {
	started := time.Now()
	res, err := being.LLM.GenerateImage(ctx, llm.ImageRequest{
		Model:          task,
		Prompt:         prompt,
		ReferencePaths: refs,
		Size:           size,
		Quality:        quality,
	})
	durMs := time.Since(started).Milliseconds()
	if err != nil {
		being.RecordAuditEventDetail(memory.AuditEvent{
			TraceID:     traceID,
			RootTraceID: rootTraceID,
			Category:    "llm",
			Action:      "image_generate",
			Channel:     channelID,
			Target:      task,
			Status:      "error",
			DurationMs:  durMs,
			Summary:     "image generation failed: " + err.Error(),
		}, map[string]any{"size": size, "quality": quality, "refs": len(refs), "err": err.Error()})
		return "", "", err
	}
	ext := ".png"
	switch res.MimeType {
	case "image/jpeg":
		ext = ".jpg"
	case "image/webp":
		ext = ".webp"
	case "image/gif":
		ext = ".gif"
	}
	outDir := filepath.Join(being.Config.HomeDir, "generated")
	_ = os.MkdirAll(outDir, 0o755)
	filename := fmt.Sprintf("img_%s_%03d%s", time.Now().Format("20060102_150405"), time.Now().Nanosecond()/1e6, ext)
	outPath := filepath.Join(outDir, filename)
	if err := os.WriteFile(outPath, res.Bytes, 0o644); err != nil {
		return "", "", fmt.Errorf("保存图片失败: %w", err)
	}
	status := "ok"
	if res.ParamsFallback {
		status = "fallback"
	}
	being.RecordAuditEventDetail(memory.AuditEvent{
		TraceID:     traceID,
		RootTraceID: rootTraceID,
		Category:    "llm",
		Action:      "image_generate",
		Channel:     channelID,
		Target:      task,
		Status:      status,
		DurationMs:  durMs,
		Summary:     fmt.Sprintf("generated %s (%d bytes)", filename, len(res.Bytes)),
	}, map[string]any{
		"path":            outPath,
		"bytes":           len(res.Bytes),
		"mime":            res.MimeType,
		"size":            size,
		"quality":         quality,
		"params_fallback": res.ParamsFallback,
		"portraits":       matchedChars,
		"refs":            len(refs),
	})
	note := fmt.Sprintf("已生成并保存到 ~/generated/%s（路径：%s）", filename, outPath)
	if len(matchedChars) > 0 {
		note += fmt.Sprintf("，已自动参考人物立绘：%s（共 %d 张）", strings.Join(matchedChars, "、"), len(refs))
	}
	if res.ParamsFallback {
		note += "（注：当前生图模型不支持指定的 size/quality 参数，已自动回退默认分辨率生成）"
	}
	return outPath, note, nil
}

func deliverGeneratedImage(
	ctx context.Context,
	being *core.Being,
	target string,
	directTrigger, botOnlyTurn, addressedTurn, partnerTurn bool,
	triggerActors []string,
	outPath, caption string,
) error {
	ch, ok := being.ChannelFor(target)
	if !ok {
		return fmt.Errorf("unknown channel %s", target)
	}
	now := time.Now().UTC()
	if allowed, reason := being.Guard.AllowSend(target, directTrigger, now); !allowed {
		return fmt.Errorf("guard denied: %s", reason)
	}
	if _, err := ch.Send(ctx, channel.OutgoingMessage{
		Channel:    target,
		Text:       caption,
		ImagePaths: []string{outPath},
	}); err != nil {
		return err
	}
	if strings.Contains(target, ":group:") {
		if !directTrigger {
			being.Guard.RecordProactiveGroupSend(target, now)
		}
		being.Guard.MarkSpoke(target, botOnlyTurn, addressedTurn, partnerTurn, triggerActors, now)
	}
	summary := strings.TrimSpace(caption) + " [发了 1 张图]"
	if err := being.Store.AppendEvent(memory.HistoryEntry{
		ID:        fmt.Sprintf("out-%d", time.Now().UnixNano()),
		Source:    ch.Name(),
		Channel:   target,
		Role:      "assistant",
		ActorID:   "self",
		ActorName: being.Config.Name,
		Kind:      "message",
		Content:   strings.TrimSpace(summary),
		MediaJSON: memory.EncodeMedia([]core.MediaAttachment{{Kind: "image", Path: outPath}}),
		Timestamp: now,
	}); err != nil {
		being.Logger.Warn("persist generated image event failed", "channel", target, "err", err)
	}
	return nil
}

// ---------------------------------------------------------------------------
// manage_portraits (lightweight visual reference asset registry)
// ---------------------------------------------------------------------------

type managePortraitsTool struct{}

func (t *managePortraitsTool) Definition() llm.ToolDefinition {
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        "manage_portraits",
			Description: "查看、登记人物立绘参考图或添加别名映射（存放在 assets/portraits/ 与 aliases.yaml）。generate_image 填 characters 时会自动按标准键和别名匹配对应参考图。",
			Parameters: schema(map[string]any{
				"action":    map[string]any{"type": "string", "enum": []string{"list", "register", "alias"}, "description": "list 查看立绘库与别名；register 登记本地图片为参考立绘；alias 为已有立绘键添加昵称/QQ号别名"},
				"character": map[string]any{"type": "string", "description": "register 或 alias 时的标准人物键（如 月白、临雀、遇健_女版）"},
				"path":      map[string]any{"type": "string", "description": "register 时的本地图片路径（支持 ~/ 或聊天缓存图片路径）"},
				"alias":     map[string]any{"type": "string", "description": "alias 时要绑定的昵称/别名/QQ号（如 轩宝、狐狐）"},
			}, "action"),
		},
	}
}

func (t *managePortraitsTool) Execute(_ context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Action    string `json:"action"`
		Character string `json:"character"`
		Path      string `json:"path"`
		Alias     string `json:"alias"`
	}
	if err := json.Unmarshal(raw, &args); err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	switch strings.ToLower(strings.TrimSpace(args.Action)) {
	case "list":
		catalog := tc.Being.Workspace.ListPortraits()
		if len(catalog) == 0 {
			return core.ToolResult{Output: "立绘参考库目前为空。"}
		}
		aliases := tc.Being.Workspace.PortraitAliases()
		var lines []string
		for k, paths := range catalog {
			aliasNote := ""
			if als := aliases[k]; len(als) > 0 {
				aliasNote = fmt.Sprintf(" [别名：%s]", strings.Join(als, "、"))
			}
			lines = append(lines, fmt.Sprintf("- %s%s（%d 张）：%s", k, aliasNote, len(paths), strings.Join(paths, ", ")))
		}
		return core.ToolResult{Output: strings.Join(lines, "\n")}
	case "register":
		src, err := resolveReadableMediaPath(tc.Being, args.Path)
		if err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		dst, err := tc.Being.Workspace.SavePortrait(args.Character, src)
		if err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		return core.ToolResult{Output: fmt.Sprintf("已为「%s」登记参考立绘：%s", args.Character, dst)}
	case "alias":
		if err := tc.Being.Workspace.SavePortraitAlias(args.Alias, args.Character); err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		return core.ToolResult{Output: fmt.Sprintf("已将别名「%s」映射到立绘键「%s」", strings.TrimSpace(args.Alias), strings.TrimSpace(args.Character))}
	default:
		return core.ToolResult{Output: "action 须为 list、register 或 alias", IsError: true}
	}
}
