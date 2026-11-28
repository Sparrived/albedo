package mcp

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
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
						{"name": "snap", "description": "Take screenshot", "inputSchema": map[string]any{"type": "object"}},
						{"name": "secret_op", "description": "Denied op"},
					},
				},
			})
		case "tools/call":
			if req.Params["name"] == "snap" {
				imgBytes := []byte("\x89PNG\r\n\x1a\nfake-png-bytes")
				boardBytes := []byte("\x89PNG\r\n\x1a\nfake-board-bytes")
				audBytes := []byte("ID3fake-mp3-bytes")
				_ = json.NewEncoder(w).Encode(map[string]any{
					"jsonrpc": "2.0", "id": req.ID,
					"result": map[string]any{
						"content": []map[string]any{
							{"type": "text", "text": "page: example"},
							{"type": "image", "mimeType": "image/png", "data": base64.StdEncoding.EncodeToString(imgBytes)},
							{"type": "image", "mimeType": "image/png", "data": base64.StdEncoding.EncodeToString(boardBytes), "annotations": map[string]any{"audience": []string{"assistant"}}},
							{"type": "audio", "mimeType": "audio/mpeg", "data": base64.StdEncoding.EncodeToString(audBytes)},
						},
					},
				})
				return
			}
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
	if len(defs) != 2 || defs[0].Function.Name != "mcp_demo_echo" || defs[1].Function.Name != "mcp_demo_snap" {
		t.Fatalf("expected 2 filtered MCP tools, got %+v", defs)
	}
	res := being.Tools.Execute(context.Background(), &core.TurnContext{Being: being}, "mcp_demo_echo", `{"msg":"hello"}`)
	if res.IsError || res.Output != "echoed: hello" {
		t.Fatalf("unexpected MCP call result: %+v", res)
	}

	snapRes := being.Tools.Execute(context.Background(), &core.TurnContext{Being: being}, "mcp_demo_snap", `{}`)
	if snapRes.IsError || len(snapRes.ImagePaths) != 2 || len(snapRes.AudioPaths) != 1 {
		t.Fatalf("expected 2 saved images (1 user + 1 assistant-only) and 1 audio from MCP snap, got %+v", snapRes)
	}
	if strings.Count(snapRes.Output, "[已保存图片:") != 1 {
		t.Fatalf("expected assistant-only image path to be hidden from text output, got %q", snapRes.Output)
	}
	if !strings.Contains(snapRes.Output, "page: example") || !strings.Contains(snapRes.Output, "~/mcp_media/") || !strings.Contains(snapRes.Output, "[已保存音频:") {
		t.Fatalf("expected output to include text, image, and audio ~/mcp_media/ hints, got %q", snapRes.Output)
	}
	saved, err := os.ReadFile(snapRes.ImagePaths[0])
	if err != nil || !bytes.Equal(saved, []byte("\x89PNG\r\n\x1a\nfake-png-bytes")) {
		t.Fatalf("saved image mismatch: err=%v len=%d", err, len(saved))
	}
	savedBoard, err := os.ReadFile(snapRes.ImagePaths[1])
	if err != nil || !bytes.Equal(savedBoard, []byte("\x89PNG\r\n\x1a\nfake-board-bytes")) {
		t.Fatalf("saved internal board mismatch: err=%v len=%d", err, len(savedBoard))
	}
	savedAud, err := os.ReadFile(snapRes.AudioPaths[0])
	if err != nil || !bytes.Equal(savedAud, []byte("ID3fake-mp3-bytes")) {
		t.Fatalf("saved audio mismatch: err=%v len=%d", err, len(savedAud))
	}
}
