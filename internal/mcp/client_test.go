package mcp

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"testing"

	"github.com/Sparrived/albedo/internal/config"
	"github.com/Sparrived/albedo/internal/core"
	"github.com/Sparrived/albedo/internal/memory"
)

func TestMCPHTTPClientDiscoveryAndToolCall(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var req struct {
			ID     any            `json:"id"`
			Method string         `json:"method"`
			Params map[string]any `json:"params"`
		}
		_ = json.NewDecoder(r.Body).Decode(&req)
		w.Header().Set("Content-Type", "application/json")
		switch req.Method {
		case "initialize":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"jsonrpc": "2.0", "id": req.ID,
				"result": map[string]any{"protocolVersion": "2024-11-05"},
			})
		case "notifications/initialized":
			w.WriteHeader(http.StatusAccepted)
		case "tools/list":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"jsonrpc": "2.0", "id": req.ID,
				"result": map[string]any{
					"tools": []map[string]any{
						{"name": "echo", "description": "Echo input", "inputSchema": map[string]any{"type": "object"}},
						{"name": "secret_op", "description": "Denied op"},
					},
				},
			})
		case "tools/call":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"jsonrpc": "2.0", "id": req.ID,
				"result": map[string]any{
					"content": []map[string]any{{"type": "text", "text": "echoed: hello"}},
				},
			})
		}
	}))
	defer srv.Close()

	dir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dir
	cfg.HomeDir = filepath.Join(dir, "home")
	ws, _ := memory.NewWorkspace(cfg.DataDir, cfg.HomeDir)
	store, _ := memory.OpenStore(cfg.DataDir)
	defer store.Close()
	being := core.NewBeing(cfg, nil, ws, store, nil)

	mgr := NewManager(nil)
	defer mgr.Close()
	mgr.ConnectAll(context.Background(), []config.MCPServer{{
		Name: "demo",
		URL:  srv.URL,
		Deny: []string{"secret_op"},
	}}, being)

	defs := being.Tools.Definitions()
	if len(defs) != 1 || defs[0].Function.Name != "mcp_demo_echo" {
		t.Fatalf("expected 1 filtered MCP tool mcp_demo_echo, got %+v", defs)
	}
	res := being.Tools.Execute(context.Background(), &core.TurnContext{Being: being}, "mcp_demo_echo", `{"msg":"hello"}`)
	if res.IsError || res.Output != "echoed: hello" {
		t.Fatalf("unexpected MCP call result: %+v", res)
	}
}
