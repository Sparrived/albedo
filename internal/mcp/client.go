package mcp

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"os"
	"os/exec"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/llm"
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
		client, err := Dial(ctx, srv)
		if err != nil {
			m.logger.Warn("mcp connect failed, skipping server", "server", srv.Name, "err", err)
			continue
		}
		tools, err := client.ListTools(ctx)
		if err != nil {
			m.logger.Warn("mcp tools/list failed", "server", srv.Name, "err", err)
			_ = client.Close()
			continue
		}
		allowSet := toSet(srv.Allow)
		denySet := toSet(srv.Deny)
		registered := 0
		for _, td := range tools {
			if len(allowSet) > 0 && !allowSet[td.Name] {
				continue
			}
			if denySet[td.Name] {
				continue
			}
			being.Tools.Register(&mcpToolAdapter{
				client:     client,
				serverName: srv.Name,
				tool:       td,
			})
			registered++
		}
		m.clients = append(m.clients, client)
		m.logger.Info("mcp server connected", "server", srv.Name, "tools", registered)
	}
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
	c := &Client{cfg: cfg, httpCli: &http.Client{Timeout: 30 * time.Second}}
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

// CallTool invokes a single MCP tool and flattens its text content blocks.
func (c *Client) CallTool(ctx context.Context, name string, args map[string]any) (string, bool, error) {
	raw, err := c.call(ctx, "tools/call", map[string]any{
		"name":      name,
		"arguments": args,
	})
	if err != nil {
		return "", true, err
	}
	var out struct {
		IsError bool `json:"isError"`
		Content []struct {
			Type string `json:"type"`
			Text string `json:"text"`
		} `json:"content"`
	}
	if err := json.Unmarshal(raw, &out); err != nil {
		return string(raw), false, nil
	}
	var parts []string
	for _, block := range out.Content {
		if block.Text != "" {
			parts = append(parts, block.Text)
		}
	}
	if len(parts) == 0 {
		return string(raw), out.IsError, nil
	}
	return strings.Join(parts, "\n"), out.IsError, nil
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
	id := c.reqSeq.Add(1)
	reqBody, _ := json.Marshal(map[string]any{
		"jsonrpc": "2.0",
		"id":      id,
		"method":  method,
		"params":  params,
	})

	if strings.TrimSpace(c.cfg.URL) != "" {
		return c.callHTTP(ctx, reqBody)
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
		_, err := c.callHTTP(ctx, body)
		return err
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	_, err := c.stdin.Write(append(body, '\n'))
	return err
}

func (c *Client) callHTTP(ctx context.Context, body []byte) (json.RawMessage, error) {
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

func (a *mcpToolAdapter) Execute(ctx context.Context, _ *core.TurnContext, raw json.RawMessage) core.ToolResult {
	var args map[string]any
	if err := json.Unmarshal(raw, &args); err != nil {
		args = map[string]any{}
	}
	out, isErr, err := a.client.CallTool(ctx, a.tool.Name, args)
	if err != nil {
		return core.ToolResult{Output: err.Error(), IsError: true}
	}
	return core.ToolResult{Output: out, IsError: isErr}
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
