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
	"time"

	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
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
			Description: "抓取一个网页或 API 的文本内容（自动清理 HTML 脚本/标签，适合读文章、看文档、查 JSON 状态）。",
			Parameters: schema(map[string]any{
				"url":       map[string]any{"type": "string", "description": "http:// 或 https:// 地址"},
				"max_chars": map[string]any{"type": "integer", "description": "最大返回字符数（默认 12000）"},
			}, "url"),
		},
	}
}

var (
	scriptStyleRe = regexp.MustCompile(`(?is)<(script|style|noscript)[^>]*>.*?</(script|style|noscript)>`)
	htmlTagRe     = regexp.MustCompile(`<[^>]+>`)
	multiSpaceRe  = regexp.MustCompile(`[ \t]+`)
	multiNewline  = regexp.MustCompile(`\n{3,}`)
)

func (t *webFetchTool) Execute(ctx context.Context, _ *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		URL      string `json:"url"`
		MaxChars int    `json:"max_chars"`
	}
	if err := json.Unmarshal(raw, &args); err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	u := strings.TrimSpace(args.URL)
	if !strings.HasPrefix(u, "http://") && !strings.HasPrefix(u, "https://") {
		return core.ToolResult{Output: "仅支持 http:// 或 https:// URL", IsError: true}
	}
	reqCtx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(reqCtx, http.MethodGet, u, nil)
	if err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	req.Header.Set("User-Agent", "Mozilla/5.0 (compatible; Albedo/1.0)")
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return core.ToolResult{Output: "请求失败: " + err.Error(), IsError: true}
	}
	defer resp.Body.Close()

	bodyBytes, err := io.ReadAll(io.LimitReader(resp.Body, 512*1024))
	if err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	text := string(bodyBytes)
	ct := strings.ToLower(resp.Header.Get("Content-Type"))
	if strings.Contains(ct, "text/html") || strings.Contains(strings.ToLower(text[:min(len(text), 200)]), "<html") {
		text = scriptStyleRe.ReplaceAllString(text, " ")
		text = htmlTagRe.ReplaceAllString(text, "\n")
		text = multiSpaceRe.ReplaceAllString(text, " ")
		text = multiNewline.ReplaceAllString(text, "\n\n")
		text = strings.TrimSpace(text)
	}
	limit := args.MaxChars
	if limit <= 0 || limit > 24000 {
		limit = 12000
	}
	if r := []rune(text); len(r) > limit {
		text = string(r[:limit]) + "\n...(内容过长已截断)"
	}
	return core.ToolResult{Output: fmt.Sprintf("HTTP %d\n%s", resp.StatusCode, text)}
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
			Description: "把你家目录、立绘库或缓存中的一张本地图片读进视觉通道直接查看。",
			Parameters: schema(map[string]any{
				"path": map[string]any{"type": "string", "description": "本地图片路径（支持 ~/ 开头）"},
			}, "path"),
		},
	}
}

func (t *readImageTool) Execute(_ context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Path string `json:"path"`
	}
	if err := json.Unmarshal(raw, &args); err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	resolved, err := resolveReadableMediaPath(tc.Being, args.Path)
	if err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	return core.ToolResult{
		Output:     "已加载图片到视觉通道: " + resolved,
		ImagePaths: []string{resolved},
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
	}
	ok := false
	for _, root := range allowedRoots {
		absRoot, _ := filepath.Abs(root)
		if absTarget == absRoot || strings.HasPrefix(absTarget, absRoot+string(filepath.Separator)) {
			ok = true
			break
		}
	}
	if !ok {
		return "", fmt.Errorf("图片路径 %q 不在允许目录（$HOME / assets / media_cache）内", raw)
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
			Description: "调用生图模型画一张图（可附参考图），保存到 ~/generated/ 并返回路径；之后你可以用 read_image 检查或直接用 send_message 发出去。",
			Parameters: schema(map[string]any{
				"prompt":           map[string]any{"type": "string", "description": "生图描述词"},
				"reference_images": map[string]any{"type": "array", "items": map[string]any{"type": "string"}, "description": "可选：参考图本地路径列表"},
			}, "prompt"),
		},
	}
}

func (t *generateImageTool) Execute(ctx context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args struct {
		Prompt          string   `json:"prompt"`
		ReferenceImages []string `json:"reference_images"`
	}
	if err := json.Unmarshal(raw, &args); err != nil || strings.TrimSpace(args.Prompt) == "" {
		return core.ToolResult{Output: "prompt 不能为空", IsError: true}
	}
	var refs []string
	for _, p := range args.ReferenceImages {
		rp, err := resolveReadableMediaPath(tc.Being, p)
		if err != nil {
			return core.ToolResult{Output: err.Error(), IsError: true}
		}
		refs = append(refs, rp)
	}
	task := tc.Being.Config.LLM.ImageTask
	if task == "" {
		task = "image_generate"
	}
	res, err := tc.Being.LLM.GenerateImage(ctx, llm.ImageRequest{
		Model:          task,
		Prompt:         args.Prompt,
		ReferencePaths: refs,
	})
	if err != nil {
		return core.ToolResult{Output: "生图失败: " + err.Error(), IsError: true}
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
	outDir := filepath.Join(tc.Being.Config.HomeDir, "generated")
	_ = os.MkdirAll(outDir, 0o755)
	filename := fmt.Sprintf("img_%s%s", time.Now().Format("20060102_150405"), ext)
	outPath := filepath.Join(outDir, filename)
	if err := os.WriteFile(outPath, res.Bytes, 0o644); err != nil {
		return core.ToolResult{Output: "保存图片失败: " + err.Error(), IsError: true}
	}
	return core.ToolResult{
		Output:     fmt.Sprintf("已生成并保存到 ~/generated/%s（路径：%s）", filename, outPath),
		ImagePaths: []string{outPath},
	}
}
