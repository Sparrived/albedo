package mcp

import (
	"bufio"
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
	"github.com/Sparrived/albedo/internal/memory"
)

// Manager manages connections to configured MCP servers (stdio or Streamable HTTP)
// and registers their discovered tools directly onto a Being.
type Manager struct {
	clients []*Client
	logger  *slog.Logger
}

// NewManager creates an MCP Manager.
func NewManager(logger *slog.Logger) *Manager {
	if logger == nil {
		logger = slog.Default()
	}
	return &Manager{logger: logger}
}

// ConnectAll initializes every configured MCP server and registers its allowed tools.
func (m *Manager) ConnectAll(ctx context.Context, servers []config.MCPServer, being *core.Being) {
	for _, srv := range servers {
		var client *Client
		var err error
		attempts := 1
		if strings.TrimSpace(srv.URL) != "" {
			attempts = 5
		}
		for i := 0; i < attempts; i++ {
			client, err = Dial(ctx, srv)
			if err == nil {
				break
			}
			if i+1 < attempts {
				select {
				case <-ctx.Done():
					return
				case <-time.After(1500 * time.Millisecond):
				}
			}
		}
		if err != nil {
			m.logger.Warn("mcp connect failed, skipping server", "server", srv.Name, "err", err)
			being.RecordAuditEventDetail(memory.AuditEvent{
				Category: "system",
				Action:   "mcp_connect",
				Target:   srv.Name,
				Status:   "error",
				Summary:  "mcp dial failed: " + err.Error(),
			}, map[string]any{"url": srv.URL, "command": srv.Command, "err": err.Error()})
			continue
		}
		tools, err := client.ListTools(ctx)
		if err != nil {
			m.logger.Warn("mcp tools/list failed", "server", srv.Name, "err", err)
			being.RecordAuditEventDetail(memory.AuditEvent{
				Category: "system",
				Action:   "mcp_connect",
				Target:   srv.Name,
				Status:   "error",
				Summary:  "mcp tools/list failed: " + err.Error(),
			}, map[string]any{"err": err.Error()})
			_ = client.Close()
			continue
		}
		allowSet := toSet(srv.Allow)
		denySet := toSet(srv.Deny)
		groupSummary := mcpGroupSummary(srv.Name, tools)
		registered := 0
		for _, td := range tools {
			if len(allowSet) > 0 && !allowSet[td.Name] {
				continue
			}
			if denySet[td.Name] {
				continue
			}
			adapter := &mcpToolAdapter{
				client:     client,
				serverName: srv.Name,
				tool:       td,
			}
			if srv.Eager {
				being.Tools.Register(adapter)
			} else {
				being.Tools.RegisterDeferred(srv.Name, groupSummary, adapter)
			}
			registered++
		}
		m.clients = append(m.clients, client)
		if strings.TrimSpace(srv.SlashURL) != "" && len(srv.SlashPrefixes) > 0 {
			being.RegisterSlashRoute(srv.SlashPrefixes, srv.SlashURL, srv.Headers)
		}
		being.RecordAuditEventDetail(memory.AuditEvent{
			Category: "system",
			Action:   "mcp_connect",
			Target:   srv.Name,
			Status:   "ok",
			Summary:  fmt.Sprintf("connected mcp %s (%d tools, deferred=%v)", srv.Name, registered, !srv.Eager),
		}, map[string]any{"tools": registered, "deferred": !srv.Eager, "slash_prefixes": srv.SlashPrefixes})
		m.logger.Info("mcp server connected", "server", srv.Name, "tools", registered, "deferred", !srv.Eager)
	}
}

func mcpGroupSummary(serverName string, tools []ToolDesc) string {
	switch strings.ToLower(strings.TrimSpace(serverName)) {
	case "phone":
		return "操控专属安卓手机（看屏、点击、滑动、刷视频、查看通知、传文件）"
	case "browser":
		return "无头浏览器交互（打开动态网页、截图、点击、填表、批量操作）"
	case "arxiv-research", "arxiv":
		return "arXiv 论文检索、章节精读、引文追踪与 GitHub 仓库深度探测"
	case "hermes":
		return "找宿主机运维伙伴小墨协作、派发宿主机任务"
	case "gacha":
		return "群友图鉴自然语言操作（/抽卡 /图鉴 等斜杠命令已自动直出）"
	}
	names := make([]string, 0, min(len(tools), 5))
	for _, t := range tools {
		if len(names) >= 5 {
			break
		}
		names = append(names, t.Name)
	}
	if len(names) > 0 {
		return "外部 MCP 工具（" + strings.Join(names, "、") + " 等）"
	}
	return "外部 MCP 扩展工具"
}

// Close shuts down all connected MCP servers.
func (m *Manager) Close() {
	for _, c := range m.clients {
		_ = c.Close()
	}
}

// ToolDesc is one tool entry returned by MCP tools/list.
type ToolDesc struct {
	Name        string         `json:"name"`
	Description string         `json:"description"`
	InputSchema map[string]any `json:"inputSchema"`
}

// Client speaks JSON-RPC 2.0 MCP over either stdio or HTTP POST.
type Client struct {
	cfg     config.MCPServer
	reqSeq  atomic.Int64
	mu      sync.Mutex
	cmd     *exec.Cmd
	stdin   io.WriteCloser
	reader  *bufio.Reader
	httpCli *http.Client
	session string
}

// Dial connects to one MCP server and completes the initialize handshake.
func Dial(ctx context.Context, cfg config.MCPServer) (*Client, error) {
	c := &Client{cfg: cfg, httpCli: &http.Client{Timeout: 180 * time.Second}}
	if strings.TrimSpace(cfg.URL) == "" {
		if strings.TrimSpace(cfg.Command) == "" {
			return nil, fmt.Errorf("mcp %q requires either command or url", cfg.Name)
		}
		cmd := exec.Command(cfg.Command, cfg.Args...)
		cmd.Env = os.Environ()
		for k, v := range cfg.Env {
			cmd.Env = append(cmd.Env, k+"="+v)
		}
		stdin, err := cmd.StdinPipe()
		if err != nil {
			return nil, err
		}
		stdout, err := cmd.StdoutPipe()
		if err != nil {
			return nil, err
		}
		if err := cmd.Start(); err != nil {
			return nil, err
		}
		c.cmd = cmd
		c.stdin = stdin
		c.reader = bufio.NewReaderSize(stdout, 128*1024)
	}

	_, err := c.call(ctx, "initialize", map[string]any{
		"protocolVersion": "2024-11-05",
		"capabilities":    map[string]any{},
		"clientInfo":      map[string]any{"name": "albedo", "version": "0.1.0"},
	})
	if err != nil {
		_ = c.Close()
		return nil, err
	}
	_ = c.notify(ctx, "notifications/initialized", map[string]any{})
	return c, nil
}

// ListTools fetches all tools exposed by this MCP server.
func (c *Client) ListTools(ctx context.Context) ([]ToolDesc, error) {
	raw, err := c.call(ctx, "tools/list", map[string]any{})
	if err != nil {
		return nil, err
	}
	var out struct {
		Tools []ToolDesc `json:"tools"`
	}
	if err := json.Unmarshal(raw, &out); err != nil {
		return nil, err
	}
	return out.Tools, nil
}

// MCPImage holds a base64-encoded image returned in an MCP tool result.
type MCPImage struct {
	Data     string
	MIMEType string
	Internal bool // true when annotations.audience is assistant-only (vision-only, not exposed as shareable file)
}

// MCPAudio holds a base64-encoded audio clip returned in an MCP tool result.
type MCPAudio struct {
	Data     string
	MIMEType string
}

// CallResult holds structured text, image, and audio blocks returned by MCP tools/call.
type CallResult struct {
	Text    string
	Images  []MCPImage
	Audios  []MCPAudio
	IsError bool
}

// CallTool invokes a single MCP tool and extracts its text and image content blocks.
func (c *Client) CallTool(ctx context.Context, name string, args map[string]any) (CallResult, error) {
	return c.CallToolWithHeaders(ctx, name, args, nil)
}

// CallToolWithHeaders invokes a single MCP tool with optional per-call trusted HTTP headers.
func (c *Client) CallToolWithHeaders(ctx context.Context, name string, args map[string]any, extraHeaders map[string]string) (CallResult, error) {
	raw, err := c.callWithHeaders(ctx, "tools/call", map[string]any{
		"name":      name,
		"arguments": args,
	}, extraHeaders)
	if err != nil {
		return CallResult{IsError: true}, err
	}
	var out struct {
		IsError bool `json:"isError"`
		Content []struct {
			Type        string `json:"type"`
			Text        string `json:"text"`
			Data        string `json:"data"`
			MIMEType    string `json:"mimeType"`
			Annotations *struct {
				Audience []string `json:"audience"`
			} `json:"annotations"`
			Resource *struct {
				Text string `json:"text"`
			} `json:"resource"`
		} `json:"content"`
	}
	if err := json.Unmarshal(raw, &out); err != nil {
		return CallResult{Text: string(raw)}, nil
	}
	var parts []string
	var images []MCPImage
	var audios []MCPAudio
	for _, block := range out.Content {
		switch strings.ToLower(strings.TrimSpace(block.Type)) {
		case "image":
			if strings.TrimSpace(block.Data) != "" {
				internal := false
				if block.Annotations != nil && len(block.Annotations.Audience) > 0 {
					hasAssistant, hasUser := false, false
					for _, aud := range block.Annotations.Audience {
						switch strings.ToLower(strings.TrimSpace(aud)) {
						case "assistant":
							hasAssistant = true
						case "user":
							hasUser = true
						}
					}
					internal = hasAssistant && !hasUser
				}
				images = append(images, MCPImage{
					Data:     strings.TrimSpace(block.Data),
					MIMEType: strings.TrimSpace(block.MIMEType),
					Internal: internal,
				})
			}
		case "audio":
			if strings.TrimSpace(block.Data) != "" {
				audios = append(audios, MCPAudio{
					Data:     strings.TrimSpace(block.Data),
					MIMEType: strings.TrimSpace(block.MIMEType),
				})
			}
		case "resource":
			if block.Resource != nil && strings.TrimSpace(block.Resource.Text) != "" {
				parts = append(parts, block.Resource.Text)
			}
		default:
			if block.Text != "" {
				parts = append(parts, block.Text)
			}
		}
	}
	text := strings.Join(parts, "\n")
	if text == "" && len(images) == 0 && len(audios) == 0 {
		text = string(raw)
	}
	return CallResult{
		Text:    text,
		Images:  images,
		Audios:  audios,
		IsError: out.IsError,
	}, nil
}

// Close terminates the underlying stdio process if any.
func (c *Client) Close() error {
	if c.stdin != nil {
		_ = c.stdin.Close()
	}
	if c.cmd != nil && c.cmd.Process != nil {
		_ = c.cmd.Process.Kill()
		_ = c.cmd.Wait()
	}
	return nil
}

func (c *Client) call(ctx context.Context, method string, params any) (json.RawMessage, error) {
	return c.callWithHeaders(ctx, method, params, nil)
}

func (c *Client) callWithHeaders(ctx context.Context, method string, params any, extraHeaders map[string]string) (json.RawMessage, error) {
	id := c.reqSeq.Add(1)
	reqBody, _ := json.Marshal(map[string]any{
		"jsonrpc": "2.0",
		"id":      id,
		"method":  method,
		"params":  params,
	})

	if strings.TrimSpace(c.cfg.URL) != "" {
		return c.callHTTP(ctx, reqBody, extraHeaders)
	}

	c.mu.Lock()
	defer c.mu.Unlock()
	if _, err := c.stdin.Write(append(reqBody, '\n')); err != nil {
		return nil, err
	}
	for {
		line, err := c.reader.ReadBytes('\n')
		if err != nil {
			return nil, err
		}
		var resp struct {
			ID     *int64          `json:"id"`
			Result json.RawMessage `json:"result"`
			Error  *struct {
				Code    int    `json:"code"`
				Message string `json:"message"`
			} `json:"error"`
		}
		if err := json.Unmarshal(bytes.TrimSpace(line), &resp); err != nil || resp.ID == nil {
			continue
		}
		if *resp.ID != id {
			continue
		}
		if resp.Error != nil {
			return nil, fmt.Errorf("mcp error %d: %s", resp.Error.Code, resp.Error.Message)
		}
		return resp.Result, nil
	}
}

func (c *Client) notify(ctx context.Context, method string, params any) error {
	body, _ := json.Marshal(map[string]any{
		"jsonrpc": "2.0",
		"method":  method,
		"params":  params,
	})
	if strings.TrimSpace(c.cfg.URL) != "" {
		_, err := c.callHTTP(ctx, body, nil)
		return err
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	_, err := c.stdin.Write(append(body, '\n'))
	return err
}

func (c *Client) callHTTP(ctx context.Context, body []byte, extraHeaders map[string]string) (json.RawMessage, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, c.cfg.URL, bytes.NewReader(body))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json, text/event-stream")
	if c.session != "" {
		req.Header.Set("Mcp-Session-Id", c.session)
	}
	for k, v := range c.cfg.Headers {
		req.Header.Set(k, v)
	}
	for k, v := range extraHeaders {
		if strings.TrimSpace(v) != "" {
			req.Header.Set(k, v)
		}
	}
	resp, err := c.httpCli.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if sid := resp.Header.Get("Mcp-Session-Id"); sid != "" {
		c.session = sid
	}
	raw, err := io.ReadAll(resp.Body)
	if err != nil {
		return nil, err
	}
	if resp.StatusCode >= 400 {
		return nil, fmt.Errorf("mcp HTTP %d: %.200s", resp.StatusCode, string(raw))
	}
	// Handle SSE-wrapped JSON-RPC response if server streams.
	payload := bytes.TrimSpace(raw)
	if bytes.Contains(payload, []byte("data:")) {
		for _, line := range bytes.Split(payload, []byte("\n")) {
			line = bytes.TrimSpace(line)
			if bytes.HasPrefix(line, []byte("data:")) {
				payload = bytes.TrimSpace(bytes.TrimPrefix(line, []byte("data:")))
			}
		}
	}
	if len(payload) == 0 {
		return nil, nil
	}
	var rpc struct {
		Result json.RawMessage `json:"result"`
		Error  *struct {
			Code    int    `json:"code"`
			Message string `json:"message"`
		} `json:"error"`
	}
	if err := json.Unmarshal(payload, &rpc); err != nil {
		return nil, err
	}
	if rpc.Error != nil {
		return nil, fmt.Errorf("mcp error %d: %s", rpc.Error.Code, rpc.Error.Message)
	}
	return rpc.Result, nil
}

type mcpToolAdapter struct {
	client     *Client
	serverName string
	tool       ToolDesc
}

func (a *mcpToolAdapter) Definition() llm.ToolDefinition {
	params := a.tool.InputSchema
	if len(params) == 0 {
		params = map[string]any{"type": "object", "properties": map[string]any{}}
	}
	return llm.ToolDefinition{
		Type: "function",
		Function: llm.ToolFunction{
			Name:        fmt.Sprintf("mcp_%s_%s", sanitizeName(a.serverName), sanitizeName(a.tool.Name)),
			Description: fmt.Sprintf("[MCP:%s] %s", a.serverName, a.tool.Description),
			Parameters:  params,
		},
	}
}

func (a *mcpToolAdapter) Execute(ctx context.Context, tc *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args map[string]any
	if err := json.Unmarshal(raw, &args); err != nil {
		args = map[string]any{}
	}
	var extraHeaders map[string]string
	if tc != nil {
		masterFlag := "false"
		if tc.TriggerIsMaster {
			masterFlag = "true"
		}
		extraHeaders = map[string]string{
			"X-Albedo-Master":   masterFlag,
			"X-Albedo-Channel":  tc.TriggerChannel,
			"X-Albedo-Actor":    url.QueryEscape(tc.TriggerActor),
			"X-Albedo-Actor-Id": tc.TriggerActorID,
		}
		if tc.TraceID != "" {
			extraHeaders["X-Albedo-Trace-Id"] = tc.TraceID
		}
		if tc.RootTraceID != "" {
			extraHeaders["X-Albedo-Root-Trace-Id"] = tc.RootTraceID
		}
	}
	res, err := a.client.CallToolWithHeaders(ctx, a.tool.Name, args, extraHeaders)
	if err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}

	var imagePaths []string
	var audioPaths []string
	var savedNotes []string
	if len(res.Images) > 0 || len(res.Audios) > 0 {
		baseDir := os.TempDir()
		inHome := false
		if tc != nil && tc.Being != nil && tc.Being.Workspace != nil && tc.Being.Workspace.HomeDir != "" {
			baseDir = filepath.Join(tc.Being.Workspace.HomeDir, "mcp_media")
			inHome = true
		}
		_ = os.MkdirAll(baseDir, 0o755)
		ts := time.Now().UnixMilli()
		for i, img := range res.Images {
			rawB64 := img.Data
			if idx := strings.Index(rawB64, ","); strings.HasPrefix(rawB64, "data:") && idx >= 0 {
				rawB64 = rawB64[idx+1:]
			}
			decoded, derr := base64.StdEncoding.DecodeString(rawB64)
			if derr != nil {
				decoded, derr = base64.RawStdEncoding.DecodeString(rawB64)
			}
			if derr != nil || len(decoded) == 0 {
				continue
			}
			ext := extFromMIME(img.MIMEType)
			filename := fmt.Sprintf("%s_%d_%d.%s", sanitizeName(a.serverName), ts, i, ext)
			destDir := baseDir
			if img.Internal {
				destDir = filepath.Join(os.TempDir(), "albedo_mcp_internal")
				_ = os.MkdirAll(destDir, 0o755)
			}
			fullPath := filepath.Join(destDir, filename)
			if werr := os.WriteFile(fullPath, decoded, 0o644); werr != nil {
				continue
			}
			imagePaths = append(imagePaths, fullPath)
			if img.Internal {
				pruneOldFiles(destDir, 20)
				continue
			}
			if inHome {
				savedNotes = append(savedNotes, fmt.Sprintf("[已保存图片: ~/mcp_media/%s]", filename))
			} else {
				savedNotes = append(savedNotes, fmt.Sprintf("[已保存图片: %s]", fullPath))
			}
		}
		for i, aud := range res.Audios {
			rawB64 := aud.Data
			if idx := strings.Index(rawB64, ","); strings.HasPrefix(rawB64, "data:") && idx >= 0 {
				rawB64 = rawB64[idx+1:]
			}
			decoded, derr := base64.StdEncoding.DecodeString(rawB64)
			if derr != nil {
				decoded, derr = base64.RawStdEncoding.DecodeString(rawB64)
			}
			if derr != nil || len(decoded) == 0 {
				continue
			}
			ext := audioExtFromMIME(aud.MIMEType)
			filename := fmt.Sprintf("%s_%d_a%d.%s", sanitizeName(a.serverName), ts, i, ext)
			fullPath := filepath.Join(baseDir, filename)
			if werr := os.WriteFile(fullPath, decoded, 0o644); werr != nil {
				continue
			}
			audioPaths = append(audioPaths, fullPath)
			if inHome {
				savedNotes = append(savedNotes, fmt.Sprintf("[已保存音频: ~/mcp_media/%s]", filename))
			} else {
				savedNotes = append(savedNotes, fmt.Sprintf("[已保存音频: %s]", fullPath))
			}
		}
		if inHome {
			pruneOldFiles(baseDir, 40)
		}
	}

	out := res.Text
	if len(savedNotes) > 0 {
		if out != "" {
			out += "\n"
		}
		out += strings.Join(savedNotes, "\n")
	}
	return core.ToolResult{
		Output:     out,
		ImagePaths: imagePaths,
		AudioPaths: audioPaths,
		IsError:    res.IsError,
	}
}

func extFromMIME(mime string) string {
	switch strings.ToLower(strings.TrimSpace(mime)) {
	case "image/jpeg", "image/jpg":
		return "jpg"
	case "image/webp":
		return "webp"
	case "image/gif":
		return "gif"
	default:
		return "png"
	}
}

func audioExtFromMIME(mime string) string {
	switch strings.ToLower(strings.TrimSpace(mime)) {
	case "audio/mpeg", "audio/mp3":
		return "mp3"
	case "audio/ogg":
		return "ogg"
	default:
		return "wav"
	}
}

func pruneOldFiles(dir string, keep int) {
	entries, err := os.ReadDir(dir)
	if err != nil || len(entries) <= keep {
		return
	}
	type fileItem struct {
		path string
		mod  time.Time
	}
	files := make([]fileItem, 0, len(entries))
	for _, e := range entries {
		if e.IsDir() {
			continue
		}
		info, err := e.Info()
		if err != nil {
			continue
		}
		files = append(files, fileItem{path: filepath.Join(dir, e.Name()), mod: info.ModTime()})
	}
	if len(files) <= keep {
		return
	}
	sort.Slice(files, func(i, j int) bool { return files[i].mod.After(files[j].mod) })
	for _, f := range files[keep:] {
		_ = os.Remove(f.path)
	}
}

func toSet(items []string) map[string]bool {
	m := make(map[string]bool, len(items))
	for _, s := range items {
		if s = strings.TrimSpace(s); s != "" {
			m[s] = true
		}
	}
	return m
}

func sanitizeName(s string) string {
	var b strings.Builder
	for _, r := range s {
		if (r >= 'a' && r <= 'z') || (r >= 'A' && r <= 'Z') || (r >= '0' && r <= '9') || r == '_' {
			b.WriteRune(r)
		} else {
			b.WriteByte('_')
		}
	}
	return b.String()
}
